//! Holds one processor of the machine at a chosen instruction for a moment,
//! while the others run on. It is asked over a socket in the abstract
//! namespace, `standstill-<pid>`, one line a connection:
//!
//! - `arm at=<hex> [cpu=<n>] [space=<hex>] [pass=<n>] [stops=<n>] [hold=<us>]`:
//!   stop at the instruction at `at`, on processor `cpu` alone, in the address
//!   space `space` alone (its CR3), from the `pass`th time it comes there
//!   (1, unless given), `stops` times (no end, unless given), `hold`
//!   microseconds each
//! - `cover at=<hex>:<hex>:<hex>,...`: puts a breakpoint instruction at each of
//!   these, said as the address the program knows, the machine's physical one,
//!   and the byte that is there now. Each is taken away as it is first come
//!   to. For a machine that is thrown away: what a capture would take of its
//!   memory is not kept right
//! - `off`
//! - `read`: what was counted since the last `arm` or `cover`
//! - `covered`: which instructions were come to since the last `cover`, in
//!   order, each with the processor and the address space that first did

use std::cell::Cell;
use std::collections::{BTreeMap, BTreeSet};
use std::io::{BufRead, BufReader, Write};
use std::os::linux::net::SocketAddrExt;
use std::os::unix::net::{SocketAddr, UnixListener, UnixStream};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Mutex, Once};
use std::time::{Duration, Instant};

use kvm_bindings::{
    KVM_GUESTDBG_ENABLE, KVM_GUESTDBG_USE_HW_BP, KVM_GUESTDBG_USE_SW_BP, kvm_guest_debug,
};
use kvm_ioctls::VcpuFd;
use vm_memory::{Bytes, GuestAddress, GuestMemoryMmap};

use super::{kick_thread, lock};

/// RFLAGS.RF: the instruction is run once without its breakpoint.
const RESUME: u64 = 1 << 16;
/// The bits of CR3 that say which address space it is: the lower ones are
/// the PCID, which the guest may give anew.
const SPACE: u64 = 0x000f_ffff_ffff_f000;
/// Address spaces remembered at most.
const MOST_SPACES: usize = 64;
/// The breakpoint instruction, and the number of the exception it raises.
const INT3: u8 = 0xcc;
const BREAKPOINT: u32 = 3;
/// The longest the processors are waited on to take on a change.
const TAKE_ON: Duration = Duration::from_secs(1);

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

/// An instruction to be covered.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
struct Place {
    at: u64,
    physical: u64,
    byte: u8,
}

impl Place {
    fn parse(word: &str) -> Option<Self> {
        let mut parts = word.split(':').map(|part| u64::from_str_radix(part, 16));
        let place = Self {
            at: parts.next()?.ok()?,
            physical: parts.next()?.ok()?,
            byte: parts.next()?.ok()?.try_into().ok()?,
        };
        (parts.next().is_none() && place.byte != INT3).then_some(place)
    }

    fn parse_all(words: &[&str]) -> Option<Vec<Self>> {
        let [word] = words else { return None };
        word.strip_prefix("at=")?
            .split(',')
            .map(Self::parse)
            .collect()
    }
}

/// The first time an instruction was come to.
struct Hit {
    at: u64,
    processor: usize,
    space: u64,
}

struct Cover {
    /// Whether the processors stop at breakpoint instructions.
    on: bool,
    /// Where one is now, by the address the program knows.
    placed: BTreeMap<u64, Place>,
    hits: Vec<Hit>,
}

impl Cover {
    /// Puts a breakpoint instruction at `place`, if what is there is what
    /// was said to be.
    fn put(&mut self, memory: &GuestMemoryMmap, place: Place) -> bool {
        let physical = GuestAddress(place.physical);
        let put = memory.read_obj::<u8>(physical).ok() == Some(place.byte)
            && memory.write_obj(INT3, physical).is_ok();
        if put {
            self.placed.insert(place.at, place);
        }
        put
    }

    /// Puts back what was at `at`: whether a breakpoint instruction was.
    fn take(&mut self, memory: &GuestMemoryMmap, at: u64) -> Option<bool> {
        let place = self.placed.remove(&at)?;
        Some(
            memory
                .write_obj(place.byte, GuestAddress(place.physical))
                .is_ok(),
        )
    }
}

#[derive(Default)]
struct Counted {
    stops: u64,
    early: u64,
    elsewhere: u64,
    /// Stops where the order was already done: another processor came there
    /// before it had taken that on.
    late: u64,
    /// Stops at an instruction no order named.
    stray: u64,
    errors: u64,
}

struct State {
    order: Option<Order>,
    /// Where the last order was, once it is done.
    done: Option<u64>,
    counted: Counted,
    spaces: BTreeSet<u64>,
    threads: Vec<libc::pthread_t>,
    /// The version each processor that has run took on.
    taken: BTreeMap<usize, u64>,
    memory: Option<GuestMemoryMmap>,
    cover: Cover,
}

impl State {
    /// Neither an order nor a breakpoint instruction is left.
    fn clear(&mut self) {
        self.order = None;
        self.cover.on = false;
        let Some(memory) = &self.memory else { return };
        while let Some(at) = self.cover.placed.keys().next().copied() {
            if self.cover.take(memory, at) == Some(false) {
                self.counted.errors += 1;
            }
        }
    }

    fn begin(&mut self) {
        self.clear();
        self.done = None;
        self.counted = Counted::default();
        self.spaces.clear();
        self.cover.hits.clear();
    }
}

static STATE: Mutex<State> = Mutex::new(State {
    order: None,
    done: None,
    counted: Counted {
        stops: 0,
        early: 0,
        elsewhere: 0,
        late: 0,
        stray: 0,
        errors: 0,
    },
    spaces: BTreeSet::new(),
    threads: Vec::new(),
    taken: BTreeMap::new(),
    memory: None,
    cover: Cover {
        on: false,
        placed: BTreeMap::new(),
        hits: Vec::new(),
    },
});
/// Raised with every change of the order; a processor takes it on before it
/// next runs, the first one before it runs at all.
static VERSION: AtomicU64 = AtomicU64::new(1);

thread_local! {
    static TAKEN: Cell<u64> = const { Cell::new(0) };
}

/// The memory of the machine whose processors are to run.
pub fn memory(memory: GuestMemoryMmap) {
    lock(&STATE).memory = Some(memory);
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
                state.begin();
                state.order = Some(order);
                changed(&state);
                "ok".to_owned()
            }
            None => "not understood".to_owned(),
        },
        ["cover", rest @ ..] => match Place::parse_all(rest) {
            Some(places) => cover(&places),
            None => "not understood".to_owned(),
        },
        ["covered"] => {
            let state = lock(&STATE);
            let hits: Vec<String> = (state.cover.hits.iter())
                .map(|hit| format!("{:x}:{}:{:x}", hit.at, hit.processor, hit.space))
                .collect();
            format!(
                "left={} stray={} errors={} hits={}",
                state.cover.placed.len(),
                state.counted.stray,
                state.counted.errors,
                hits.join(",")
            )
        }
        ["off"] => {
            let mut state = lock(&STATE);
            state.clear();
            changed(&state);
            "ok".to_owned()
        }
        ["read"] => {
            let state = lock(&STATE);
            let counted = &state.counted;
            let spaces: Vec<String> = state.spaces.iter().map(|at| format!("{at:x}")).collect();
            format!(
                "stops={} early={} elsewhere={} late={} stray={} errors={} spaces={}",
                counted.stops,
                counted.early,
                counted.elsewhere,
                counted.late,
                counted.stray,
                counted.errors,
                spaces.join(",")
            )
        }
        _ => "not understood".to_owned(),
    }
}

/// The processors stop at breakpoint instructions before the first is put
/// anywhere: one that did not would hand it to the guest.
fn cover(places: &[Place]) -> String {
    let version = {
        let mut state = lock(&STATE);
        if state.memory.is_none() {
            return "error: the machine's memory is not known".to_owned();
        }
        state.begin();
        state.cover.on = true;
        changed(&state)
    };
    let since = Instant::now();
    loop {
        let mut state = lock(&STATE);
        if state.taken.values().all(|taken| *taken >= version) {
            let State { memory, cover, .. } = &mut *state;
            let Some(memory) = memory else {
                return "error: the machine's memory is not known".to_owned();
            };
            let absent: Vec<String> = (places.iter())
                .filter(|place| !cover.put(memory, **place))
                .map(|place| format!("{:x}", place.at))
                .collect();
            return format!(
                "placed={} absent={}",
                places.len() - absent.len(),
                absent.join(",")
            );
        }
        if since.elapsed() > TAKE_ON {
            state.clear();
            changed(&state);
            return "error: a processor does not run".to_owned();
        }
        drop(state);
        std::thread::sleep(Duration::from_micros(200));
    }
}

fn changed(state: &State) -> u64 {
    let version = VERSION.fetch_add(1, Ordering::SeqCst) + 1;
    for thread in &state.threads {
        kick_thread(*thread);
    }
    version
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
    if state.cover.on {
        debug.control |= KVM_GUESTDBG_ENABLE | KVM_GUESTDBG_USE_SW_BP;
    }
    if vcpu.set_guest_debug(&debug).is_err() {
        state.counted.errors += 1;
    }
    state.taken.insert(id, version);
    TAKEN.with(|taken| taken.set(version));
}

/// Processor `id` stopped at `at` for the exception `kind`: holds it there
/// when that is what was asked for, then lets it go on.
pub fn stopped(id: usize, vcpu: &VcpuFd, kind: u32, at: u64) {
    let space = vcpu.get_sregs().ok().map(|special| special.cr3 & SPACE);
    let mut state = lock(&STATE);
    if kind == BREAKPOINT {
        came_to(&mut state, id, space.unwrap_or(0), at);
        return;
    }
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
                state.done = Some(at);
                changed(&state);
            }
        }
        Some(Came::Early) => state.counted.early += 1,
        Some(Came::Elsewhere) => state.counted.elsewhere += 1,
        None if state.done == Some(at) => state.counted.late += 1,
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

/// The processor came to a breakpoint instruction. It has not run it, and runs
/// what was there before when it goes on.
fn came_to(state: &mut State, processor: usize, space: u64, at: u64) {
    let State {
        memory,
        cover,
        counted,
        ..
    } = state;
    match memory.as_ref().and_then(|memory| cover.take(memory, at)) {
        Some(back) => {
            counted.errors += u64::from(!back);
            cover.hits.push(Hit {
                at,
                processor,
                space,
            });
        }
        // Another processor came there at the same moment.
        None if cover.hits.iter().any(|hit| hit.at == at) => {}
        None => counted.stray += 1,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_place_is_three_numbers_and_not_a_breakpoint_already() {
        let place = Place {
            at: 0x401d94,
            physical: 0x5d94,
            byte: 0x8b,
        };
        assert_eq!(Place::parse("401d94:5d94:8b"), Some(place));
        assert_eq!(Place::parse("401d94:5d94"), None);
        assert_eq!(Place::parse("401d94:5d94:8b:1"), None);
        assert_eq!(Place::parse("401d94:5d94:18b"), None);
        assert_eq!(Place::parse("401d94:5d94:cc"), None);
        assert_eq!(
            Place::parse_all(&["at=1:2:3,4:5:6"]).map(|all| all.len()),
            Some(2)
        );
        assert_eq!(Place::parse_all(&["at="]), None);
        assert_eq!(Place::parse_all(&[]), None);
    }

    #[test]
    fn a_breakpoint_goes_only_where_the_byte_is_as_said_and_the_byte_comes_back() {
        let memory = GuestMemoryMmap::<()>::from_ranges(&[(GuestAddress(0), 0x1000)])
            .expect("a page of memory");
        memory.write_obj(0x8b_u8, GuestAddress(0x10)).expect("room");
        let read = || memory.read_obj::<u8>(GuestAddress(0x10)).expect("a byte");
        let place = Place {
            at: 0x401010,
            physical: 0x10,
            byte: 0x8b,
        };
        let mut cover = Cover {
            on: true,
            placed: BTreeMap::new(),
            hits: Vec::new(),
        };
        assert!(!cover.put(
            &memory,
            Place {
                byte: 0x89,
                ..place
            }
        ));
        assert!(!cover.put(
            &memory,
            Place {
                physical: 0x9000,
                ..place
            }
        ));
        assert_eq!(read(), 0x8b);
        assert!(cover.put(&memory, place));
        assert_eq!(read(), INT3);
        assert_eq!(cover.take(&memory, 0x401010), Some(true));
        assert_eq!(read(), 0x8b);
        assert_eq!(cover.take(&memory, 0x401010), None);
    }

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
