import argparse
import os
import pathlib
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).parent.parent))
from lab import snapshot  # noqa: E402
from standstill import __main__ as command  # noqa: E402
from standstill import code, find, monitor, search  # noqa: E402
from standstill import program as programs  # noqa: E402
from standstill.recipe import Recipe  # noqa: E402

LISTING = """
shop:     file format elf64-x86-64

0000000000401d90 <sell>:
  401d90:\tf3 0f 1e fa          \tendbr64
  401d94:\t8b 05 26 3b 0c 00    \tmov    0xc3b26(%rip),%eax        # 4c58c0 <stock>
  401d9a:\t85 c0                \ttest   %eax,%eax
  401d9c:\t7e 1f                \tjle    401dbd <sell+0x2d>
  401d9e:\t8b 05 1c 3b 0c 00    \tmov    0xc3b1c(%rip),%eax        # 4c58c0 <stock>
  401da4:\t83 e8 01             \tsub    $0x1,%eax
  401da7:\t89 05 13 3b 0c 00    \tmov    %eax,0xc3b13(%rip)        # 4c58c0 <stock>
  401dad:\t48 63 ff             \tmovslq %edi,%rdi
  401dbd:\tc3                   \tret
"""


class Tests(unittest.TestCase):
    def test_a_recipe_comes_back_from_its_file_as_it_was(self):
        recipe = Recipe("pnt_1", 0x401D9A, 0, 0x5000, passes=3, hold_us=7)
        with tempfile.TemporaryDirectory() as folder:
            recipe.save(path := pathlib.Path(folder) / "recipe.json")
            self.assertEqual(Recipe.load(path), recipe)
        self.assertEqual(recipe.order(), "arm at=401d9a cpu=0 space=5000 pass=3 stops=1 hold=7")
        swaps = Recipe("pnt_1", 0x401D9A, None, 0x5000, watch="0:7:-:1:8", swap_us=5)
        self.assertEqual(swaps.order(), "arm at=401d9a space=5000 pass=1 stops=1 hold=20000 watch=0:7:-:1:8 swap=5")
        self.assertEqual(swaps.order("99:-:-:1:8"), "arm at=401d9a space=5000 pass=1 stops=1 hold=20000 watch=99:-:-:1:8 swap=5")

    def test_what_a_monitor_counted(self):
        counted = monitor.Counted.parse("stops=1 early=2 elsewhere=3 late=0 stray=0 errors=0 spaces=5000,6000")
        self.assertEqual((counted.stops, counted.early, counted.spaces), (1, 2, (0x5000, 0x6000)))
        self.assertEqual(monitor.Counted.parse("stops=0 early=0 elsewhere=0 late=0 stray=0 errors=0 spaces=").spaces, ())

    def test_only_monitors_are_found_among_sockets(self):
        sockets = "0: 2 0 10000 1 01 5 @standstill-71\n0: 2 0 0 1 01 6 /run/standstill-9\n0: 2 0 0 1 01 7 @other-3\n"
        self.assertEqual(monitor.listening(sockets), {71})

    def test_the_race_is_open_from_after_the_look_until_the_take(self):
        instructions = code.parse(LISTING)
        self.assertEqual(len(instructions), 9)
        self.assertEqual(sorted(snapshot.window(instructions)), [0x401D9A, 0x401D9C, 0x401D9E, 0x401DA4, 0x401DA7])

    def test_what_may_touch_memory_that_another_thread_does(self):
        self.assertEqual([i.at for i in code.parse(LISTING) if i.shared()], [0x401D94, 0x401D9E, 0x401DA7])
        for text, shared in {
            "lock xadd %eax,(%rdi)": True, "xchg %rax,0x2f(%rip) # 4080 <opened>": True, "cmpl $0x0,0x8(%rax,%rbx,4)": True,
            "mov %fs:0x28,%rax": False, "mov 0x18(%rsp),%rax": False, "mov %rax,-0x8(%rbp)": False,
            "call 1190 <pthread_mutex_unlock@plt>": True, "call 15a0 <sell>": False,
            "lea 0x4(%rdi),%rax": False, "nopw 0x0(%rax,%rax,1)": False, "call *0x2fe2(%rip) # 3fc0 <main@plt>": False,
            "call 2490 <operator delete(void*)@plt>": True, "call 15a0 <queueDelete(queue*)>": False, "test %al,%al": False,
            "mov %rax,%rbx": False, "jmp 1139 <f(int)+0x9>": False,
        }.items():
            self.assertEqual(code.Instruction(1, text).shared(), shared, text)

    def test_the_memory_an_instruction_uses(self):
        for text, operand, size, writes in (
            ("mov 0x2a9c(%rip),%eax # 4050 <stock>", "559a00004050:-:-:1:4", 4, False),
            ("mov %eax,0x2a90(%rip) # 4050 <stock>", "559a00004050:-:-:1:4", 4, True),
            ("movzbl (%rsi),%esi", "0:6:-:1:1", 1, False),
            ("mov (%rdi),%rdi", "0:7:-:1:8", 8, False),
            ("mov 0x4(%rdi),%edi", "4:7:-:1:4", 4, False),
            ("vmovq %xmm0,(%rdx)", "0:2:-:1:8", 8, True),
            ("movl $0x1,(%rax,%rdi,4)", "0:0:7:4:4", 4, True),
            ("movq $0x0,-0x8(,%r15,8)", "fffffffffffffff8:-:15:8:8", 8, True),
            ("lock xadd %eax,(%rdi)", "0:7:-:1:4", 4, True),
            ("lock subl $0x1,0x10(%rbx)", "10:3:-:1:4", 4, True),
            ("cmpb $0x0,0x2b4d(%rip) # 4028 <completed.0>", "559a00004028:-:-:1:1", 1, False),
            ("cmp %rbx,0x28c5(%rip) # 4010 <rounds>", "559a00004010:-:-:1:8", 8, False),
            ("call 1190 <pthread_mutex_unlock@plt>", "0:7:-:1:8", 8, None),
            ("mov %r8w,0x2(%r9)", "2:9:-:1:2", 2, True),
            ("mov %sil,(%rax)", "0:0:-:1:1", 1, True),
        ):
            instruction = code.Instruction(1, text)
            self.assertEqual((instruction.operand(0x559A00000000), instruction.size(), instruction.writes()),
                             (operand, size, writes), text)

    def test_who_touched_the_memory_and_from_where(self):
        program = [code.Instruction(0x1000, "call 2000 <free@plt>", length=5), code.Instruction(0x1005, "mov %rax,(%rdi)", length=3),
                   code.Instruction(0x1008, "nop", length=1)]
        maps = "5000-7000 r-xp 00001000 fe:00 9 /shop\n8000-9000 r-xp 00000000 fe:00 7 /lib/libc.so.6\n"
        process = code.Process(7, 0x4000, {}, maps)
        said = ("cpu=0 at=404c size=4 touches=5008:1:a000:-30:1.5005.5009,8010:1:a000:5:5005.77,8010:1:b000:6:5005,"
                "5008:0:a000:-7:5005,ffffffff81000000:1:a000:8:")
        own, libc, kernel = search.touches(said, process, program, 0xA000)
        self.assertEqual((own.instruction, own.callers, own.writes()), (program[1], (program[0],), True))
        self.assertEqual((libc.instruction, libc.file, libc.callers, libc.writes()), (None, "libc.so.6", (program[0],), None))
        self.assertEqual([one.calls() for one in program], ["free", "", ""])
        self.assertEqual((kernel.file, kernel.callers), ("the kernel", ()))
        reads, writes = code.Instruction(1, "mov (%rdi),%eax"), code.Instruction(1, "mov %eax,(%rdi)")
        self.assertIs(search.other_side(reads, [own]), own)
        self.assertIsNone(search.other_side(reads, [own], just_before_us=20))
        self.assertIs(search.other_side(reads, [own, libc]), libc)
        self.assertIsNone(search.other_side(reads, [kernel]))
        # One during the hold is told before one just before it, and of those the last.
        early, later = (search.Touch(1, when, writes, "shop", ()) for when in (-150, -20))
        self.assertIs(search.other_side(reads, [early, later, libc]), libc)
        self.assertIs(search.other_side(reads, [early, later]), later)
        look = search.Touch(1, 3, reads, "shop", ())
        self.assertIsNone(search.other_side(reads, [look]))
        self.assertIs(search.other_side(writes, [look]), look)
        self.assertEqual(search.touches("cpu=- at=0 size=0 touches=", process, program, 0xA000), [])

    def test_an_instruction_is_found_in_the_machine_s_memory(self):
        maps = ("5500000000-5500001000 r--p 00000000 fe:00 9 /shop\n5500001000-5500003000 r-xp 00001000 fe:00 9 /shop\n"
                "7f0000000000-7f0000001000 r-xp 00000000 fe:00 7 /lib/libc.so.6\n7ff000000000-7ff000001000 rw-p 00000000 00:00 0\n")
        base, run = code.ranges(maps, "/shop")
        self.assertEqual((base, run), (0x5500000000, [(0x5500001, 2)]))
        # The first page is in memory, the second is not.
        pages = code.frames(run[0][0], struct.pack("<2Q", 1 << 63 | 1 << 55 | 0x1234, 0))
        process = code.Process(7, base, pages)
        self.assertEqual(process.place(code.Instruction(0x1189, "", byte=0x8B)), "5500001189:1234189:8b")
        self.assertIsNone(process.place(code.Instruction(0x2189, "", byte=0x8B)))
        with self.assertRaises(ValueError):
            code.ranges(maps, "/other")

    def test_a_search_goes_to_a_later_pass_only_while_nothing_broke_and_the_work_comes_there_again(self):
        once, twice, never = (code.Instruction(at, "") for at in (1, 2, 3))

        def tried(point, boot, recipe, work):
            stops = recipe.passes <= {1: 1, 2: 2, 3: 9}[recipe.at]
            return search.Tried(recipe.at == breaks and recipe.passes == 2, int(stops), 0, 0, 0, 0, 0.1)

        covered = search.Covered(3, 3, 0x5000, [once, twice, never])
        for breaks, last in {2: 2, 0: 3}.items():
            with mock.patch.object(search, "tried", tried):
                tries = list(search.hold("p", "b", code.Process(7, 0, {}), covered, lambda copy: False))
            # They run side by side, and are told in order all the same.
            asked = [(t.recipe.at, t.recipe.passes) for t in tries]
            self.assertEqual(asked[:6], [(1, 1), (2, 1), (3, 1), (1, 2), (2, 2), (3, 2)])
            self.assertEqual(max(passes for _, passes in asked), last)
            self.assertEqual([t.recipe.passes for t in tries if t.tried.broke], [2] if breaks else [])
        self.assertEqual(asked[6:], [(2, 3), (3, 3)])

    def test_when_no_hold_breaks_it_the_threads_change_places(self):
        def tried(point, boot, recipe, work):
            return search.Tried(bool(recipe.at == 0x4002 and recipe.swap_us), int(recipe.passes == 1), 0, 0, 0, 0, 0.1)

        # Of the last it is not known what memory it uses.
        program = [code.Instruction(1, "mov %eax,(%rdi)"), code.Instruction(2, "mov 0x8(%rbx),%rdi"), code.Instruction(3, "mov %fs:0x8(%rax),%rdi")]
        with mock.patch.object(search, "tried", tried):
            tries = list(search.hold("p", "b", code.Process(7, 0x4000, {}), search.Covered(3, 3, 0x5000, program), lambda copy: ""))
        asked = [(t.recipe.at - 0x4000, t.recipe.passes, t.recipe.hold_us, t.recipe.watch, t.recipe.swap_us) for t in tries]
        self.assertEqual(asked, [(1, 1, 20000, "", 0), (2, 1, 20000, "", 0), (3, 1, 20000, "", 0), (1, 2, 20000, "", 0), (2, 2, 20000, "", 0),
                                 (3, 2, 20000, "", 0), (1, 1, 200000, "0:7:-:1:4", 20000), (2, 1, 200000, "8:3:-:1:8", 20000)])
        self.assertEqual([t.repeats() for t in tries], [False] * 7 + [True])

    def test_a_search_can_be_shared_among_hosts_and_ends_when_the_time_is_over(self):
        program = [code.Instruction(at, "mov %eax,(%rdi)") for at in range(1, 8)]
        came = [program[n] for n in (6, 0, 3, 4)]
        parts = [[one.at for one in find.share(program, came, (which, 3))] for which in (1, 2, 3)]
        self.assertEqual(parts, [[7, 1, 4], [5], []])
        self.assertEqual(command._part("2/3"), (2, 3))
        for wrong in ("0/3", "4/3", "2", "a/b", "-1/3"):
            with self.assertRaises(argparse.ArgumentTypeError):
                command._part(wrong)
        clock = iter(range(100))
        with mock.patch.object(search, "tried", lambda *words: search.Tried(False, 1, 0, 0, 0, 0, 0.1)), \
                mock.patch.object(search.time, "monotonic", lambda: next(clock)):
            tries = list(search.hold("p", "b", code.Process(7, 0, {}), search.Covered(7, 7, 1, program), lambda copy: "", at_once=1, until=4))
        self.assertEqual([t.recipe.at for t in tries], [1, 2, 3, 4, 5])
        found = find.Found("p", "b", program, search.Covered(7, 7, 1, program), [], tries, 4.0, None, None, [], True)
        self.assertIn("the time was over: 5 of the 7 places were held at, 0 with a swap", find.report(found))

    def test_a_fork_that_could_not_be_made_is_made_once_more(self):
        fine = search.Tried(False, 1, 0, 0, 0, 0, 0.1)
        with mock.patch.object(search.time, "sleep"):
            with mock.patch.object(search, "tried", side_effect=[RuntimeError("vx"), fine]):
                self.assertEqual(search.sure("p", "b", None, lambda copy: ""), fine)
            with mock.patch.object(search, "tried", side_effect=RuntimeError("vx")), self.assertRaises(RuntimeError):
                search.sure("p", "b", None, lambda copy: "")

    def test_what_a_broken_program_says_may_be_no_text(self):
        with tempfile.TemporaryDirectory() as folder:
            pathlib.Path(folder, "vx").write_text("#!/bin/sh\nprintf '139\\n\\272\\213'\n")
            pathlib.Path(folder, "vx").chmod(0o755)
            with mock.patch.dict(os.environ, PATH=f"{folder}:{os.environ['PATH']}"):
                said = search.machines.vx("machine", "exec")
        self.assertEqual(programs.how(said, 10), "it died of SIGSEGV, saying '\ufffd\ufffd'")

    def test_how_a_program_is_started(self):
        self.assertEqual(programs.Program("a/pigz", ("-p", "2", "a b")).begin(), "LD_PRELOAD=/standstill/gate.so /pigz -p 2 'a b'")
        self.assertEqual(programs.Program("pigz", env=("LD_LIBRARY_PATH=/", "A=b c=d"), guard=True).begin(),
                         "LD_LIBRARY_PATH=/ A='b c=d' LD_PRELOAD=/standstill/gate.so:/standstill/guard.so /pigz")
        self.assertEqual(programs.Program("shop", waits=True).begin(), "/shop")

    def test_a_break_that_does_not_repeat_is_by_chance_and_does_not_end_the_search(self):
        held = []

        def tried(point, boot, recipe, work):
            held.append((recipe.at, recipe.passes))
            by_chance = recipe.at == 1 and held.count((1, 1)) == 1
            return search.Tried(by_chance or (recipe.at, recipe.passes) == (2, 2), 1, 0, 0, 0, 0, 0.1)

        covered = search.Covered(2, 2, 0x5000, [code.Instruction(1, ""), code.Instruction(2, "")])
        with mock.patch.object(search, "tried", tried):
            tries = list(search.hold("p", "b", code.Process(7, 0, {}), covered, lambda copy: False))
        self.assertEqual([(t.recipe.at, t.recipe.passes, t.tried.broke, t.again, t.repeats()) for t in tries],
                         [(1, 1, True, 0, False), (2, 1, False, 0, False), (1, 2, False, 0, False), (2, 2, True, 5, True)])

    def test_a_program_that_breaks_while_it_is_covered_does_not_hide_the_rest(self):
        program = [code.Instruction(at, "", byte=0x8B) for at in (0x1001, 0x1002, 0x1003, 0x1004)]
        process, orders = code.Process(7, 0, {1: 9}), []
        # The first run dies after two, the second goes on to the third, the last adds none.
        runs = iter([("1002:0:5000,1001:1:5000", True), ("1003:0:5000", False), ("", False)])

        def ask(pid, line):
            if line.startswith("cover "):
                orders.append(line.count(":8b"))
                return f"placed={orders[-1]} absent="
            return f"left=0 stray=0 errors=0 hits={now[0]}"

        def work(copy):
            now[:] = next(runs)
            return now[1]

        now = []
        with mock.patch.object(search.monitor, "ask", ask), mock.patch.object(search.machines, "fork"):
            covered = search.cover("p", "b", process, program, work)
        self.assertEqual([i.at for i in covered.came], [0x1002, 0x1001, 0x1003])
        self.assertEqual((covered.placed, covered.space, covered.runs, covered.broke, orders), (4, 0x5000, 3, 1, [4, 2, 1]))

    def test_how_a_program_ended(self):
        class Here:
            def run(self, script, within):
                return subprocess.run(["sh", "-c", script.replace(programs.AT, folder)], capture_output=True, text=True, check=True).stdout

        for said, status, check, how in (
            ("all well", "0", None, ""),
            ("two  sold\n", "1", None, "it ended with status 1, saying 'two sold'"),
            ("", "139", None, "it died of SIGSEGV"),
            ("wrong=1", "0", "grep -q wrong=0", "it ended with status 0, saying 'wrong=1'"),
            ("wrong=0", "3", "grep -q wrong=0  # whatever the status", ""),
            ("", None, None, "it did not end in 1 s"),
        ):
            with self.subTest(how), tempfile.TemporaryDirectory() as folder:
                pathlib.Path(folder, "said").write_text(said)
                if status:
                    pathlib.Path(folder, "status").write_text(status + "\n")
                program = programs.Program("shop", within=1, **{"check": check} if check else {})
                self.assertEqual(program.work(Here()), how)
                self.assertTrue(pathlib.Path(folder, "go").exists())

    def test_the_command_finds_saves_and_replays(self):
        at, broke, fine = code.Instruction(0x10, "mov %eax,(%rdi)"), search.Tried(True, 1, 0, 0, 0, 0, 0.1, "it died of SIGSEGV"), \
            search.Tried(False, 1, 0, 0, 0, 0, 0.1)
        recipe = Recipe("pnt_1", 0x5010, None, 0x6000)
        race = find.Race("mov %eax,(%rdi)", "sell shop.c:28", True, "0x99", 4, "mov (%rdi),%eax", ["sell shop.c:27"], False, 7, "", "0x5000")
        found = find.Found("pnt_1", "b", [at], search.Covered(1, 1, 0x6000, [at]), [fine], [search.Try(at, recipe, broke, 5)], 1.0,
                           race, recipe, [broke] * 20)
        asked = []
        with tempfile.TemporaryDirectory() as folder, mock.patch("builtins.print") as printed:
            out = f"{folder}/found.json"
            with mock.patch.object(command, "find", lambda program, *more: asked.append((program, more)) or found):
                self.assertEqual(command.main(["find", "--check", "true", "--out", out, "./shop", "1", "--check", "x"]), 1)
            self.assertEqual(asked, [(programs.Program("./shop", ("1", "--check", "x"), "true"), (3, 20000, 2, (1, 1), None))])
            self.assertIn("replayed: 20 of 20 broke", printed.call_args_list[0].args[0])
            for tries, status in (([broke, broke], 0), ([broke, fine], 1)):
                with mock.patch.object(command, "replay", lambda *words: asked.append(words) or tries), \
                        mock.patch.object(command.machines, "boot_disk", lambda point: "b"):
                    self.assertEqual(command.main(["replay", out, "--times", "2"]), status)
                self.assertEqual((asked[-1][0], asked[-1][1], asked[-1][3]), (recipe, "b", 2))
            # What is no recipe, and what goes wrong in any way, is never told as a race.
            pathlib.Path(out).write_text("{}")
            for words in (["replay", out], ["find", out], ["find", f"{folder}/none"]):
                with mock.patch("sys.stderr"):
                    self.assertEqual(command.run(words), 2)
            with mock.patch.object(command, "find", side_effect=KeyError("x")), mock.patch("sys.stderr"):
                self.assertEqual(command.run(["find", out]), 2)
        # Nothing found: nothing saved, and status 0.
        nothing = find.Found("pnt_1", "b", [at], found.covered, [fine], [search.Try(at, recipe, fine)], 1.0, None, None, [])
        with mock.patch.object(command, "find", lambda *words: nothing), mock.patch("builtins.print"):
            self.assertEqual(command.main(["find", "--out", "/nowhere/found.json", "./shop"]), 0)

    @unittest.skipUnless(sys.platform == "linux" and shutil.which("gcc"), "needs Linux")
    def test_a_program_is_kept_before_its_main_and_then_runs_as_ever(self):
        root = pathlib.Path(__file__).parent.parent
        with tempfile.TemporaryDirectory() as folder:
            subprocess.run(["gcc", "-O2", "-pthread", "-o", f"{folder}/shop", root / "guest/shop.c"], check=True)
            kept = subprocess.Popen([f"{folder}/shop", "1"], stdout=subprocess.PIPE, text=True,
                                    env={"LD_PRELOAD": programs.gate(folder, folder)})
            try:
                until = time.monotonic() + 5
                while not pathlib.Path(folder, "here").exists() and time.monotonic() < until:
                    time.sleep(0.01)
                time.sleep(0.1)
                self.assertIsNone(kept.poll())
                pathlib.Path(folder, "go").touch()
                self.assertTrue(kept.communicate(timeout=5)[0].startswith("rounds=1 sold_twice="))
            finally:
                kept.kill()

    @unittest.skipUnless(sys.platform == "linux" and shutil.which("gcc") and shutil.which("sudo"), "needs Linux")
    def test_a_real_process_is_found_with_every_one_of_its_instructions(self):
        class Here:
            def run(self, script):
                return subprocess.run(["sudo", "sh", "-c", script], capture_output=True, text=True, check=True).stdout

        root = pathlib.Path(__file__).parent.parent
        with tempfile.TemporaryDirectory() as folder:
            program = str(pathlib.Path(folder) / "shop")
            subprocess.run(["gcc", "-O2", "-g", "-pthread", "-o", program, root / "guest/shop.c"], check=True)
            with subprocess.Popen([program, "wait", folder + "/go"]) as waits:
                try:
                    time.sleep(0.2)
                    process = code.process(Here(), program, program)
                    shared = code.shared(program)
                    self.assertEqual(process.pid, waits.pid)
                    self.assertTrue(process.base)
                    self.assertGreater(len(shared), 20)
                    self.assertTrue(all(process.place(instruction) for instruction in shared))
                    function, line = code.source(program, code.of(program, "sell")[1].at)[0]
                    self.assertEqual((function, line.split(":")[0]), ("sell", "shop.c"))
                finally:
                    waits.kill()


if __name__ == "__main__":
    unittest.main()
