//! Holds one processor of the machine at a chosen instruction for a moment,
//! while the others run on. It is asked over a socket in the abstract
//! namespace, `standstill-<pid>`, one line a connection:
//!
//! - `arm at=<hex> [cpu=<n>] [space=<hex>] [pass=<n>] [stops=<n>] [hold=<us>]`:
//!   stop at the instruction at `at`, on processor `cpu` alone, in the address
//!   space `space` alone (its CR3), from the `pass`th time it comes there
//!   (1, unless given), `stops` times (no end, unless given), `hold`
//!   microseconds each
//! - `off`
//! - `read`: what was counted since the last `arm`

use std::cell::Cell;
use std::collections::BTreeSet;
use std::io::{BufRead, BufReader, Write};
use std::os::linux::net::SocketAddrExt;
use std::os::unix::net::{SocketAddr, UnixListener, UnixStream};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Mutex, Once};
use std::time::Duration;

use kvm_bindings::{KVM_GUESTDBG_ENABLE, KVM_GUESTDBG_USE_HW_BP, kvm_guest_debug};
use kvm_ioctls::VcpuFd;

use super::{kick_thread, lock};

/// RFLAGS.RF: the instruction is run once without its breakpoint.
const RESUME: u64 = 1 << 16;
/// The bits of CR3 that say which address space it is: the lower ones are
/// the PCID, which the guest may give anew.
const SPACE: u64 = 0x000f_ffff_ffff_f000;
/// Address spaces remembered at most.
const MOST_SPACES: usize = 64;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
struct Order {
    at: u64,
    processor: Option<usize>,
    space: Option<u64>,
    /// Times it still comes there before the first stop.
    before: u64,
    left: Option<u64>,
    hold: Duration,
}

/// What a processor that came to a breakpoint does.
#[derive(Debug, PartialEq, Eq)]
enum Came {
    /// It is held. `last`: the order is done with this stop.
    Held { hold: Duration, last: bool },
    /// It came there before the pass that was asked for.
    Early,
    /// Another program has the same address.
    Elsewhere,
}

impl Order {
    fn parse(words: &[&str]) -> Option<Self> {
        let mut at = None;
        let mut order = Self {
            at: 0,
            processor: None,
            space: None,
            before: 0,
            left: None,
            hold: Duration::ZERO,
        };
        let hex = |value: &str| u64::from_str_radix(value.trim_start_matches("0x"), 16).ok();
        for word in words {
            let (name, value) = word.split_once('=')?;
            match name {
                "at" => at = Some(hex(value)?),
                "cpu" => order.processor = Some(value.parse().ok()?),
                "space" => order.space = Some(hex(value)? & SPACE),
                "pass" => order.before = value.parse::<u64>().ok()?.checked_sub(1)?,
                "stops" => order.left = Some(value.parse().ok().filter(|stops| *stops > 0)?),
                "hold" => order.hold = Duration::from_micros(value.parse().ok()?),
                _ => return None,
            }
        }
        order.at = at?;
        Some(order)
    }

    fn came(&mut self, space: Option<u64>) -> Came {
        if self.space.is_some() && self.space != space {
            return Came::Elsewhere;
        }
        if self.before > 0 {
            self.before -= 1;
            return Came::Early;
        }
        self.left = self.left.map(|left| left.saturating_sub(1));
        Came::Held {
            hold: self.hold,
            last: self.left == Some(0),
        }
    }
}

#[derive(Default)]
struct Counted {
    stops: u64,
    early: u64,
    elsewhere: u64,
    /// Stops at an instruction no order names any more.
    stray: u64,
    errors: u64,
}

struct State {
    order: Option<Order>,
    counted: Counted,
    spaces: BTreeSet<u64>,
    threads: Vec<libc::pthread_t>,
}

static STATE: Mutex<State> = Mutex::new(State {
    order: None,
    counted: Counted {
        stops: 0,
        early: 0,
        elsewhere: 0,
        stray: 0,
        errors: 0,
    },
    spaces: BTreeSet::new(),
    threads: Vec::new(),
});
/// Raised with every change of the order; a processor takes it on before it
/// next runs.
static VERSION: AtomicU64 = AtomicU64::new(0);

thread_local! {
    static TAKEN: Cell<u64> = const { Cell::new(0) };
}

/// Listens for orders, for the machine whose processors run on `threads`.
pub fn listen(threads: Vec<libc::pthread_t>) {
    static ONCE: Once = Once::new();
    lock(&STATE).threads = threads;
    ONCE.call_once(|| {
        let name = format!("standstill-{}", std::process::id());
        let spawned = SocketAddr::from_abstract_name(name.as_bytes())
            .and_then(|address| UnixListener::bind_addr(&address))
            .and_then(|listener| {
                std::thread::Builder::new()
                    .name("virtax-hold".into())
                    .spawn(move || {
                        for stream in listener.incoming().flatten() {
                            let _ = answer(&stream);
                        }
                    })
            });
        if let Err(error) = spawned {
            tracing::warn!(%error, "the machine's processors cannot be held: nothing listens");
        }
    });
}

fn answer(mut stream: &UnixStream) -> std::io::Result<()> {
    stream.set_read_timeout(Some(Duration::from_secs(5)))?;
    let mut line = String::new();
    BufReader::new(stream).read_line(&mut line)?;
    writeln!(stream, "{}", obey(&line))
}

fn obey(line: &str) -> String {
    let words: Vec<&str> = line.split_whitespace().collect();
    match words.as_slice() {
        ["arm", rest @ ..] => match Order::parse(rest) {
            Some(order) => {
                let mut state = lock(&STATE);
                state.order = Some(order);
                state.counted = Counted::default();
                state.spaces.clear();
                changed(&state);
                "ok".to_owned()
            }
            None => "not understood".to_owned(),
        },
        ["off"] => {
            let mut state = lock(&STATE);
            state.order = None;
            changed(&state);
            "ok".to_owned()
        }
        ["read"] => {
            let state = lock(&STATE);
            let counted = &state.counted;
            let spaces: Vec<String> = state.spaces.iter().map(|at| format!("{at:x}")).collect();
            format!(
                "stops={} early={} elsewhere={} stray={} errors={} spaces={}",
                counted.stops,
                counted.early,
                counted.elsewhere,
                counted.stray,
                counted.errors,
                spaces.join(",")
            )
        }
        _ => "not understood".to_owned(),
    }
}

fn changed(state: &State) {
    VERSION.fetch_add(1, Ordering::SeqCst);
    for thread in &state.threads {
        kick_thread(*thread);
    }
}

/// Takes on the newest order, before processor `id` runs.
pub fn before_run(id: usize, vcpu: &VcpuFd) {
    let version = VERSION.load(Ordering::SeqCst);
    if TAKEN.with(Cell::get) == version {
        return;
    }
    let mut state = lock(&STATE);
    let mut debug = kvm_guest_debug::default();
    if let Some(order) = state.order
        && order.processor.is_none_or(|its| its == id)
    {
        debug.control = KVM_GUESTDBG_ENABLE | KVM_GUESTDBG_USE_HW_BP;
        debug.arch.debugreg[0] = order.at;
        // Breakpoint 0, on execution.
        debug.arch.debugreg[7] = 0x402;
    }
    if vcpu.set_guest_debug(&debug).is_err() {
        state.counted.errors += 1;
    }
    TAKEN.with(|taken| taken.set(version));
}

/// The processor stopped at `at`: holds it there when that is what was asked
/// for, then lets it go on.
pub fn stopped(vcpu: &VcpuFd, at: u64) {
    let space = vcpu.get_sregs().ok().map(|special| special.cr3 & SPACE);
    let mut state = lock(&STATE);
    let came = match state.order.as_mut() {
        Some(order) if order.at == at => Some(order.came(space)),
        _ => None,
    };
    if came.is_some()
        && let Some(space) = space
        && state.spaces.len() < MOST_SPACES
    {
        state.spaces.insert(space);
    }
    let mut hold = Duration::ZERO;
    match came {
        Some(Came::Held { hold: asked, last }) => {
            state.counted.stops += 1;
            hold = asked;
            if last {
                state.order = None;
                changed(&state);
            }
        }
        Some(Came::Early) => state.counted.early += 1,
        Some(Came::Elsewhere) => state.counted.elsewhere += 1,
        None => state.counted.stray += 1,
    }
    drop(state);
    if !hold.is_zero() {
        std::thread::sleep(hold);
    }
    let gone_on = vcpu.get_regs().and_then(|mut plain| {
        plain.rflags |= RESUME;
        vcpu.set_regs(&plain)
    });
    if gone_on.is_err() {
        lock(&STATE).counted.errors += 1;
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn order(line: &str) -> Option<Order> {
        Order::parse(&line.split_whitespace().collect::<Vec<_>>())
    }

    #[test]
    fn an_order_without_an_address_or_with_an_unknown_word_is_refused() {
        assert_eq!(order("cpu=0"), None);
        assert_eq!(order("at=401000 colour=red"), None);
        assert_eq!(order("at=401000 pass=0"), None);
        assert_eq!(order("at=401000 stops=0"), None);
        assert!(order("at=0x401000").is_some());
    }

    #[test]
    fn it_is_held_from_the_pass_asked_for_and_as_often_as_asked() {
        let mut order = order("at=401000 pass=3 stops=2 hold=7").expect("an order");
        let hold = Duration::from_micros(7);
        assert_eq!(order.came(Some(1)), Came::Early);
        assert_eq!(order.came(Some(1)), Came::Early);
        assert_eq!(order.came(Some(1)), Came::Held { hold, last: false });
        assert_eq!(order.came(Some(1)), Came::Held { hold, last: true });
    }

    #[test]
    fn another_program_at_the_same_address_is_let_through_and_not_counted_as_a_pass() {
        let mut order = order("at=401000 space=5000 pass=2 stops=1").expect("an order");
        assert_eq!(order.came(Some(0x6000)), Came::Elsewhere);
        assert_eq!(order.came(None), Came::Elsewhere);
        assert_eq!(order.came(Some(0x5000)), Came::Early);
        assert_eq!(order.came(Some(0x6000)), Came::Elsewhere);
        assert!(matches!(
            order.came(Some(0x5000)),
            Came::Held { last: true, .. }
        ));
    }
}
