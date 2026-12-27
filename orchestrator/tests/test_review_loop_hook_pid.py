"""Windows handle types in review_loop_hook._pid_alive (64-bit HANDLE truncation guard)."""
import ctypes
import os
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve()
ORCH = HERE.parents[1]
sys.path.insert(0, str(ORCH))
import review_loop_hook as hook  # noqa: E402


class TestPidAliveHandleTypes(unittest.TestCase):
    def test_current_pid_is_alive(self):
        self.assertTrue(hook._pid_alive(os.getpid()))

    def test_bad_inputs_are_false(self):
        for bad in (None, "", "abc", 0, -5):
            self.assertFalse(hook._pid_alive(bad))

    @unittest.skipUnless(os.name == "nt", "Windows handle types only")
    def test_kernel32_uses_pointer_sized_handles(self):
        hook._pid_alive(os.getpid())
        k32 = ctypes.windll.kernel32
        # A default c_int restype truncates a 64-bit HANDLE; OpenProcess must be c_void_p.
        self.assertIs(k32.OpenProcess.restype, ctypes.c_void_p)
        self.assertEqual(k32.OpenProcess.argtypes[2], ctypes.c_uint32)
        self.assertIs(k32.CloseHandle.argtypes[0], ctypes.c_void_p)
        self.assertIs(k32.GetExitCodeProcess.argtypes[0], ctypes.c_void_p)

    def test_missing_pid_is_dead(self):
        # pid 2**31-1 does not exist on this host; OpenProcess returns no handle.
        self.assertFalse(hook._pid_alive(2147483647))


if __name__ == "__main__":
    unittest.main()
