//! Holds one thread of the machine at a chosen instruction for a moment, while
//! the others run on, and its processor too: it takes its interrupts, and may
//! turn to another thread. It is asked over a socket in the abstract
//! namespace, `standstill-<pid>`, one line a connection:
//!
//! - `arm at=<hex> [cpu=<n>] [space=<hex>] [pass=<n>] [stops=<n>] [hold=<us>]
//!   [watch=<hex>:<register>:<register>:<scale>:<size>] [swap=<us>]`:
//!   stop at the instruction at `at`, on processor `cpu` alone, in the address
//!   space `space` alone (its CR3), from the `pass`th time it comes there
//!   (1, unless given), `stops` times (no end, unless given), `hold`
//!   microseconds each. `watch` is memory the instruction uses, as it says it
//!   itself: a number, a register and a scaled register (`-` for none) to add
//!   up, and 1, 2, 4 or 8 bytes. Who touches it until the hold ends is noted.
//!   Said as a number alone, it is watched from the start, and none is missed.
//!   With `swap`, only who writes to it is noted, and the first of the
//!   program's other threads to do so during the hold changes places with the
//!   held one: that goes on at once, and the writer is held after its write,
//!   for `swap` microseconds
//! - `cover at=<hex>:<hex>:<hex>,...`: puts a breakpoint instruction at each of
//!   these, said as the address the program knows, the machine's physical one,
//!   and the byte that is there now. Each is taken away as it is first come
//!   to. For a machine that is thrown away: what a capture would take of its
//!   memory is not kept right
//! - `off`
//! - `read`: what was counted since the last `arm` or `cover`
//! - `touched`: the processor that was held, the memory that was watched, and
//!   each touch: the address after the instruction, the processor, its address
//!   space, how many microseconds after the hold began (less than 0: before),
//!   and what its stack held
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
    KVM_GUESTDBG_ENABLE, KVM_GUESTDBG_USE_HW_BP, KVM_GUESTDBG_USE_SW_BP, kvm_debug_exit_arch,
    kvm_guest_debug, kvm_regs,
};
use kvm_ioctls::VcpuFd;
use vm_memory::{Bytes, GuestAddress, GuestMemoryMmap};

use super::{kick_thread, lock};

/// RFLAGS.RF: the instruction is run once without its breakpoint.
const RESUME: u64 = 1 << 16;
/// The bits of CR3 that say which address space it is: the lower ones are
/// the PCID, which the guest may give anew.
const SPACE: u64 = 0x000f_ffff_ffff_f000;
/// CR4.LA57: the guest's page tables have five levels, not four.
const FIVE_LEVELS: u64 = 1 << 12;
/// Address spaces remembered at most.
const MOST_SPACES: usize = 64;
/// Where the program's part of an address space is over.
const KERNEL: u64 = 1 << 63;
/// The breakpoint instruction, and the number of the exception it raises.
const INT3: u8 = 0xcc;
const BREAKPOINT: u32 = 3;
/// The longest the processors are waited on to take on a change.
const TAKE_ON: Duration = Duration::from_secs(1);
/// How long a held thread's processor waits between two looks.
const PEEK: Duration = Duration::from_micros(50);
/// Touches of watched memory noted at most, the last ones, and words of the stack with each.
const MOST_TOUCHES: usize = 32;
const WORDS: u64 = 96;
/// DR6: breakpoint 0, the instruction, was the one, or 1, the watched memory. A
/// processor may leave one set from before.
const CAME: u64 = 1 << 0;
const WATCHED: u64 = 1 << 1;

/// Memory an instruction uses.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
struct Operand {
    plus: u64,
    base: Option<usize>,
    index: Option<usize>,
    scale: u64,
    size: u64,
}

impl Operand {
    fn parse(word: &str) -> Option<Self> {
        let register = |name: &str| match name {
            "-" => Some(None),
            name => name.parse().ok().filter(|number| *number < 16).map(Some),
        };
        let parts: Vec<&str> = word.split(':').collect();
        let [plus, base, index, scale, size] = parts.as_slice() else {
            return None;
        };
        Some(Self {
            plus: u64::from_str_radix(plus, 16).ok()?,
            base: register(base)?,
            index: register(index)?,
            scale: scale.parse().ok()?,
            size: size
                .parse()
                .ok()
                .filter(|size| matches!(size, 1 | 2 | 4 | 8))?,
        })
    }

    fn fixed(&self) -> bool {
        self.base.is_none() && self.index.is_none()
    }

    /// What a debug register can watch of it: it wants a multiple of the size.
    fn watch(&self, regs: &kvm_regs, writes: bool) -> Watch {
        let numbered = [
            regs.rax, regs.rcx, regs.rdx, regs.rbx, regs.rsp, regs.rbp, regs.rsi, regs.rdi,
            regs.r8, regs.r9, regs.r10, regs.r11, regs.r12, regs.r13, regs.r14, regs.r15,
        ];
        let value = |register: Option<usize>| register.map_or(0, |number| numbered[number]);
        let at = self
            .plus
            .wrapping_add(value(self.base))
            .wrapping_add(value(self.index).wrapping_mul(self.scale));
        Watch {
            at: at & !(self.size - 1),
            size: self.size,
            writes,
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
struct Watch {
    at: u64,
    size: u64,
    /// Whether reads are let by.
    writes: bool,
}

impl Watch {
    /// DR7 for breakpoint 1, on writes, and on reads too unless they are let by.
    fn control(self) -> u64 {
        let length = match self.size {
            1 => 0,
            2 => 1,
            8 => 2,
            _ => 3,
        };
        let kind = if self.writes { 1 } else { 3 };
        1 << 10 | 1 << 2 | kind << 20 | length << 22
    }
}

/// The thread that is held, by its address space and its stack: the guest may
/// have it go on on another processor.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
struct Holding {
    at: u64,
    space: Option<u64>,
    stack: Option<u64>,
    until: Instant,
    /// How long another thread is held that writes to the watched memory.
    swap: Option<Duration>,
}

impl Holding {
    fn is(&self, space: Option<u64>, stack: Option<u64>) -> bool {
        self.space == space && self.stack == stack
    }

    /// Who is held from now on, when a thread wrote to the watched memory and
    /// is now at `after`: that one, if it is another of the same program and
    /// in the program's own part of the memory.
    fn struck(
        &self,
        now: Instant,
        space: Option<u64>,
        stack: Option<u64>,
        after: u64,
    ) -> Option<Self> {
        let swap = self.swap.filter(|_| now < self.until)?;
        let other = self.space == space && self.stack != stack && after < KERNEL;
        other.then_some(Self {
            at: after,
            space,
            stack,
            until: now + swap,
            swap: None,
        })
    }
}

/// A processor used the watched memory.
struct Touch {
    when: Instant,
    after: u64,
    processor: usize,
    space: u64,
    stack: Vec<u64>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
struct Order {
    at: u64,
    processor: Option<usize>,
    space: Option<u64>,
    /// Times it still comes there before the first stop.
    before: u64,
    left: Option<u64>,
    hold: Duration,
    watch: Option<Operand>,
    swap: Option<Duration>,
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
            watch: None,
            swap: None,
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
                "watch" => order.watch = Some(Operand::parse(value)?),
                "swap" => order.swap = Some(Duration::from_micros(value.parse().ok()?)),
                _ => return None,
            }
        }
        order.at = at?;
        (order.swap.is_none() || order.watch.is_some()).then_some(order)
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
    /// Holds that went over to a thread that wrote to the watched memory.
    swaps: u64,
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
    /// Where a thread was held or let go by, once that is over.
    done: BTreeSet<u64>,
    counted: Counted,
    spaces: BTreeSet<u64>,
    threads: Vec<libc::pthread_t>,
    /// The version each processor that has run took on.
    taken: BTreeMap<usize, u64>,
    memory: Option<GuestMemoryMmap>,
    cover: Cover,
    /// What is watched now, and what was last.
    watch: Option<Watch>,
    watched: Option<Watch>,
    holding: Option<Holding>,
    /// The processor of the thread that was held last, and since when.
    held: Option<(usize, Instant)>,
    touches: Vec<Touch>,
}

impl State {
    /// Neither an order nor a breakpoint instruction is left.
    fn clear(&mut self) {
        self.order = None;
        self.holding = None;
        self.watch = None;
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
        self.done.clear();
        self.counted = Counted::default();
        self.spaces.clear();
        self.cover.hits.clear();
        self.watched = None;
        self.held = None;
        self.touches.clear();
    }

    /// Whether something is or was to stop at the instruction at `at`.
    fn names(&self, at: u64) -> bool {
        self.holding.is_some_and(|holding| holding.at == at)
            || self.order.is_some_and(|order| order.at == at)
            || self.done.contains(&at)
    }

    fn watch(&mut self, watch: Watch) {
        self.watch = Some(watch);
        self.watched = Some(watch);
    }
}

static STATE: Mutex<State> = Mutex::new(State {
    order: None,
    done: BTreeSet::new(),
    counted: Counted {
        stops: 0,
        swaps: 0,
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
    watch: None,
    watched: None,
    holding: None,
    held: None,
    touches: Vec::new(),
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
                if let Some(operand) = order.watch.filter(Operand::fixed) {
                    state.watch(operand.watch(&kvm_regs::default(), order.swap.is_some()));
                }
                changed(&state);
                "ok".to_owned()
            }
            None => "not understood".to_owned(),
        },
        ["cover", rest @ ..] => match Place::parse_all(rest) {
            Some(places) => cover(&places),
            None => "not understood".to_owned(),
        },
        ["touched"] => {
            let state = lock(&STATE);
            let watched = state.watched.unwrap_or(Watch {
                at: 0,
                size: 0,
                writes: false,
            });
            let touches: Vec<String> = (state.touches.iter())
                .map(|touch| {
                    let stack: Vec<String> = (touch.stack.iter())
                        .map(|word| format!("{word:x}"))
                        .collect();
                    format!(
                        "{:x}:{}:{:x}:{}:{}",
                        touch.after,
                        touch.processor,
                        touch.space,
                        state.held.map_or(0, |(_, since)| after(since, touch.when)),
                        stack.join(".")
                    )
                })
                .collect();
            let held = (state.held).map_or("-".to_owned(), |(held, _)| held.to_string());
            format!(
                "cpu={held} at={:x} size={} touches={}",
                watched.at,
                watched.size,
                touches.join(",")
            )
        }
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
                "stops={} swaps={} early={} elsewhere={} late={} stray={} errors={} spaces={}",
                counted.stops,
                counted.swaps,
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
    let ordered = (state.order)
        .filter(|order| order.processor.is_none_or(|its| its == id))
        .map(|order| order.at);
    // A held thread is stopped wherever the guest has it go on.
    if let Some(at) = state.holding.map(|holding| holding.at).or(ordered) {
        debug.control = KVM_GUESTDBG_ENABLE | KVM_GUESTDBG_USE_HW_BP;
        debug.arch.debugreg[0] = at;
        // Breakpoint 0, on execution.
        debug.arch.debugreg[7] = 0x402;
    }
    if let Some(watch) = state.watch {
        debug.control |= KVM_GUESTDBG_ENABLE | KVM_GUESTDBG_USE_HW_BP;
        debug.arch.debugreg[1] = watch.at;
        debug.arch.debugreg[7] |= watch.control();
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

/// Processor `id` stopped, as `debug` says: holds it there when that is what
/// was asked for, then lets it go on.
pub fn stopped(id: usize, vcpu: &VcpuFd, debug: kvm_debug_exit_arch) {
    let now = Instant::now();
    let at = debug.pc;
    let space = vcpu.get_sregs().ok().map(|special| special.cr3 & SPACE);
    let mut state = lock(&STATE);
    if debug.exception == BREAKPOINT {
        came_to(&mut state, id, space.unwrap_or(0), at);
        return;
    }
    // A watched touch stops after its instruction: nothing is to be skipped.
    if !(debug.dr6 & CAME != 0 && state.names(at))
        && debug.dr6 & WATCHED != 0
        && state.watched.is_some()
    {
        if state.watch.is_some() {
            let stack = stack(&state, vcpu);
            if state.touches.len() == MOST_TOUCHES {
                state.touches.remove(0);
            }
            state.touches.push(Touch {
                when: now,
                after: at,
                processor: id,
                space: space.unwrap_or(0),
                stack,
            });
            let stack = stack_at(vcpu);
            if let Some(writer) =
                (state.holding).and_then(|held| held.struck(now, space, stack, at))
            {
                state.counted.swaps += 1;
                state.done.insert(at);
                state.holding = Some(writer);
                state.watch = None;
                changed(&state);
            }
        }
        return;
    }
    if let Some(holding) = state.holding
        && holding.at == at
    {
        let still = now < holding.until;
        if still && holding.is(space, stack_at(vcpu)) {
            // It is not let past the instruction: it stops there again, and
            // the processor sees to its interrupts in between.
            drop(state);
            std::thread::sleep(PEEK.min(holding.until - now));
            return;
        }
        if still {
            state.counted.late += 1;
        } else {
            state.holding = None;
            if state.order.is_none() {
                state.watch = None;
            }
            changed(&state);
        }
        drop(state);
        go_on(vcpu);
        return;
    }
    let operand = state.order.and_then(|order| order.watch);
    let swap = state.order.and_then(|order| order.swap);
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
            state.held = Some((id, now));
            if let Some(operand) = operand
                && let Ok(regs) = vcpu.get_regs()
            {
                state.watch(operand.watch(&regs, swap.is_some()));
            }
            if !hold.is_zero() {
                state.holding = Some(Holding {
                    at,
                    space,
                    stack: stack_at(vcpu),
                    until: now + hold,
                    swap,
                });
            }
            if last {
                state.order = None;
                state.done.insert(at);
            }
            if last || operand.is_some() || !hold.is_zero() {
                changed(&state);
            }
        }
        Some(Came::Early) => state.counted.early += 1,
        Some(Came::Elsewhere) => state.counted.elsewhere += 1,
        None if state.done.contains(&at) => state.counted.late += 1,
        None => state.counted.stray += 1,
    }
    drop(state);
    if hold.is_zero() {
        go_on(vcpu);
    }
}

/// Lets the processor run the instruction it stopped at.
fn go_on(vcpu: &VcpuFd) {
    let gone_on = vcpu.get_regs().and_then(|mut plain| {
        plain.rflags |= RESUME;
        vcpu.set_regs(&plain)
    });
    if gone_on.is_err() {
        lock(&STATE).counted.errors += 1;
    }
}

/// Where the stack of what runs on the processor is: no two threads of a
/// program have the same.
fn stack_at(vcpu: &VcpuFd) -> Option<u64> {
    vcpu.get_regs().ok().map(|regs| regs.rsp)
}

/// The microseconds from `since` to `when`, less than 0 when it came before.
fn after(since: Instant, when: Instant) -> i128 {
    let micros = |span: Duration| i128::try_from(span.as_micros()).unwrap_or(i128::MAX);
    match when.checked_duration_since(since) {
        Some(span) => micros(span),
        None => -micros(since.duration_since(when)),
    }
}

/// The words at the top of the processor's stack, as far as they are in memory.
fn stack(state: &State, vcpu: &VcpuFd) -> Vec<u64> {
    let (Some(memory), Ok(regs), Ok(special)) = (&state.memory, vcpu.get_regs(), vcpu.get_sregs())
    else {
        return Vec::new();
    };
    let levels = if special.cr4 & FIVE_LEVELS != 0 { 5 } else { 4 };
    (0..WORDS)
        .map_while(|number| {
            let at = (regs.rsp & !7).wrapping_add(number * 8);
            let physical = physical(memory, special.cr3, levels, at)?;
            memory.read_obj(GuestAddress(physical)).ok()
        })
        .collect()
}

/// Where the guest's page tables put `at`.
fn physical(memory: &GuestMemoryMmap, cr3: u64, levels: u32, at: u64) -> Option<u64> {
    let mut table = cr3 & SPACE;
    for level in (0..levels).rev() {
        let shift = 12 + 9 * level;
        let entry: u64 = memory
            .read_obj(GuestAddress(table + (at >> shift & 511) * 8))
            .ok()?;
        if entry & 1 == 0 {
            return None;
        }
        // A page of 1 GiB or 2 MiB.
        if (level == 1 || level == 2) && entry & 1 << 7 != 0 {
            let within = (1 << shift) - 1;
            return Some(entry & SPACE & !within | at & within);
        }
        table = entry & SPACE;
    }
    Some(table | at & 0xfff)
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
    fn watched_memory_is_where_the_instruction_s_registers_say() {
        let regs = kvm_regs {
            rdi: 0x7000,
            r15: 3,
            ..Default::default()
        };
        // -0x4(%rdi,%r15,8), 4 bytes.
        let operand = Operand::parse("fffffffffffffffc:7:15:8:4").expect("an operand");
        let watch = operand.watch(&regs, false);
        assert_eq!((watch.at, watch.size), (0x7014, 4));
        assert_eq!(watch.control(), 0xf0_0404);
        assert!(!operand.fixed());
        // What is not at a multiple of its size is watched from the one below.
        let fixed = Operand::parse("404c:-:-:1:8").expect("an operand");
        assert!(fixed.fixed());
        assert_eq!(fixed.watch(&regs, false).at, 0x4048);
        assert_eq!(fixed.watch(&regs, false).control(), 0xb0_0404);
        assert_eq!(fixed.watch(&regs, true).control(), 0x90_0404);
        assert_eq!(Operand::parse("404c:-:-:1:3"), None);
        assert_eq!(Operand::parse("404c:16:-:1:4"), None);
        assert_eq!(Operand::parse("404c:-:-:1"), None);
    }

    #[test]
    fn another_thread_or_another_program_is_not_the_one_that_is_held() {
        let holding = Holding {
            at: 0x401000,
            space: Some(0x5000),
            stack: Some(0x7ff0),
            until: Instant::now(),
            swap: None,
        };
        assert!(holding.is(Some(0x5000), Some(0x7ff0)));
        assert!(!holding.is(Some(0x5000), Some(0x8ff0)));
        assert!(!holding.is(Some(0x6000), Some(0x7ff0)));
        assert!(!holding.is(Some(0x5000), None));
    }

    #[test]
    fn a_hold_goes_over_to_another_thread_that_writes_while_it_lasts() {
        let now = Instant::now();
        let holding = Holding {
            at: 0x401000,
            space: Some(0x5000),
            stack: Some(0x7ff0),
            until: now + Duration::from_millis(20),
            swap: Some(Duration::from_millis(3)),
        };
        let (space, other) = (holding.space, Some(0x8ff0));
        let writer = Holding {
            at: 0x402000,
            space,
            stack: other,
            until: now + Duration::from_millis(3),
            swap: None,
        };
        assert_eq!(holding.struck(now, space, other, 0x402000), Some(writer));
        // The held one itself, another program, the kernel, and a hold that is over.
        assert_eq!(holding.struck(now, space, holding.stack, 0x402000), None);
        assert_eq!(holding.struck(now, Some(0x6000), other, 0x402000), None);
        assert_eq!(holding.struck(now, space, other, KERNEL | 0x2000), None);
        assert_eq!(holding.struck(holding.until, space, other, 0x402000), None);
        // The writer keeps its hold, and one without a swap does too.
        assert_eq!(writer.struck(now, space, holding.stack, 0x401003), None);
    }

    #[test]
    fn an_address_is_found_by_the_guest_s_page_tables() {
        let memory =
            GuestMemoryMmap::<()>::from_ranges(&[(GuestAddress(0), 0x10000)]).expect("some memory");
        let put = |at: u64, entry: u64| memory.write_obj(entry, GuestAddress(at)).expect("room");
        let at = 0x7f12_3456_7abc_u64;
        let index = |level: u32| (at >> (12 + 9 * level) & 511) * 8;
        put(0x1000 + index(3), 0x2000 | 7);
        put(0x2000 + index(2), 0x3000 | 7);
        put(0x3000 + index(1), 0x4000 | 7);
        // The bit that forbids running what is there is no part of the address.
        put(0x4000 + index(0), 1 << 63 | 0x9000 | 7);
        assert_eq!(physical(&memory, 0x1abc, 4, at), Some(0x9abc));
        assert_eq!(physical(&memory, 0x1abc, 4, at + 0x1000), None);
        put(0x5000 + index(4), 0x1000 | 7);
        assert_eq!(physical(&memory, 0x5000, 5, at), Some(0x9abc));
        put(0x3000 + index(1), 0x4000_0000 | 1 << 7 | 7);
        assert_eq!(
            physical(&memory, 0x1000, 4, at),
            Some(0x4000_0000 | at & 0x1f_ffff)
        );
        put(0x3000 + index(1), 0);
        assert_eq!(physical(&memory, 0x1000, 4, at), None);
    }

    #[test]
    fn a_touch_before_the_hold_is_told_as_less_than_nothing() {
        let since = Instant::now() + Duration::from_secs(1);
        assert_eq!(after(since, since + Duration::from_micros(7)), 7);
        assert_eq!(after(since, since), 0);
        assert_eq!(after(since, since - Duration::from_micros(30)), -30);
    }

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
        assert_eq!(order("at=401000 swap=5"), None);
        assert!(order("at=401000 swap=5 watch=0:7:-:1:8").is_some());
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
