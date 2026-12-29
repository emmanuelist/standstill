import pathlib
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).parent.parent))
from lab import snapshot  # noqa: E402
from standstill import code, monitor  # noqa: E402
from standstill.recipe import Recipe  # noqa: E402

LISTING = """
shop:     file format elf64-x86-64

0000000000401d90 <sell>:
  401d90:\tendbr64
  401d94:\tmov    0xc3b26(%rip),%eax        # 4c58c0 <stock>
  401d9a:\ttest   %eax,%eax
  401d9c:\tjle    401dbd <sell+0x2d>
  401d9e:\tmov    0xc3b1c(%rip),%eax        # 4c58c0 <stock>
  401da4:\tsub    $0x1,%eax
  401da7:\tmov    %eax,0xc3b13(%rip)        # 4c58c0 <stock>
  401dad:\tmovslq %edi,%rdi
  401dbd:\tret
"""


class Tests(unittest.TestCase):
    def test_a_recipe_comes_back_from_its_file_as_it_was(self):
        recipe = Recipe("pnt_1", 0x401D9A, 0, 0x5000, passes=3, hold_us=7)
        with tempfile.TemporaryDirectory() as folder:
            recipe.save(path := pathlib.Path(folder) / "recipe.json")
            self.assertEqual(Recipe.load(path), recipe)
        self.assertEqual(recipe.order(), "arm at=401d9a cpu=0 space=5000 pass=3 stops=1 hold=7")

    def test_what_a_monitor_counted(self):
        counted = monitor.Counted.parse("stops=1 early=2 elsewhere=3 stray=0 errors=0 spaces=5000,6000")
        self.assertEqual((counted.stops, counted.early, counted.spaces), (1, 2, (0x5000, 0x6000)))
        self.assertEqual(monitor.Counted.parse("stops=0 early=0 elsewhere=0 stray=0 errors=0 spaces=").spaces, ())

    def test_only_monitors_are_found_among_sockets(self):
        sockets = "0: 2 0 10000 1 01 5 @standstill-71\n0: 2 0 0 1 01 6 /run/standstill-9\n0: 2 0 0 1 01 7 @other-3\n"
        self.assertEqual(monitor.listening(sockets), {71})

    def test_the_race_is_open_from_after_the_look_until_the_take(self):
        instructions = code.parse(LISTING)
        self.assertEqual(len(instructions), 9)
        self.assertEqual(sorted(snapshot.window(instructions)), [0x401D9A, 0x401D9C, 0x401D9E, 0x401DA4, 0x401DA7])


if __name__ == "__main__":
    unittest.main()
