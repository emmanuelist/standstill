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
from standstill import code, monitor, search  # noqa: E402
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
            "lea 0x4(%rdi),%rax": False, "nopw 0x0(%rax,%rax,1)": False, "call *0x2fe2(%rip) # 3fc0 <main@plt>": False,
            "mov %rax,%rbx": False, "jmp 1139 <f(int)+0x9>": False,
        }.items():
            self.assertEqual(code.Instruction(1, text).shared(), shared, text)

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
        asked = []

        def tried(point, boot, recipe, work):
            asked.append((recipe.at, recipe.passes))
            stops = recipe.passes <= {1: 1, 2: 2, 3: 9}[recipe.at]
            return search.Tried(recipe.at == breaks and recipe.passes == 2, int(stops), 0, 0, 0, 0, 0.1)

        covered = search.Covered(3, 3, 0x5000, [once, twice, never])
        for breaks, last in {2: 2, 0: 3}.items():
            asked.clear()
            with mock.patch.object(search, "tried", tried):
                tries = list(search.hold("p", "b", code.Process(7, 0, {}), covered, lambda copy: False))
            self.assertEqual(asked[:6], [(1, 1), (2, 1), (3, 1), (1, 2), (2, 2), (3, 2)])
            self.assertEqual(max(passes for _, passes in asked), last)
            self.assertEqual([t.recipe.passes for t in tries if t.tried.broke], [2] if breaks else [])
        self.assertEqual(asked[6:], [(2, 3), (3, 3)])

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
