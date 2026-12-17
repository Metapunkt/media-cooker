"""Platform shims (media_cooker.compat): the POSIX paths are the old behaviour; the Windows paths are exercised with
mocks here and for real on a Windows runner.

    python -m unittest tests.test_compat
"""
import json
import os
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from media_cooker import compat, jobs, sheets, stop  # noqa: E402
from media_cooker.project import Project  # noqa: E402
from media_cooker.runtime import Runtime  # noqa: E402

WIN_FLAGS = {"CREATE_NEW_PROCESS_GROUP": 0x200, "CREATE_NO_WINDOW": 0x08000000}


def windows():
    """Pretend to be on Windows: compat.WINDOWS and the subprocess constants that only exist there."""
    patches = [mock.patch.object(compat, "WINDOWS", True)]
    patches += [mock.patch.object(subprocess, k, v, create=True) for k, v in WIN_FLAGS.items()]
    return patches


class FakeMsvcrt:
    """msvcrt.locking with Windows' rules: one holder per byte range, LK_NBLCK fails at once when held."""
    LK_UNLCK, LK_LOCK, LK_NBLCK = 0, 1, 2

    def __init__(self, busy_tries=0):
        self.held = set()
        self.busy_tries = busy_tries
        self.calls = []

    def locking(self, fd, mode, nbytes):
        self.calls.append((fd, mode, nbytes))
        if mode == self.LK_UNLCK:
            self.held.discard(fd)
            return
        if self.busy_tries > 0:
            self.busy_tries -= 1
            raise PermissionError(13, "Permission denied")
        if self.held - {fd}:
            raise PermissionError(13, "Permission denied")
        self.held.add(fd)


class RealLocks(unittest.TestCase):
    """Real locks on this OS (fcntl on POSIX, msvcrt on Windows): two handles on one file exclude each other."""

    def test_exclusive_non_blocking_and_release(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "lock"
            with open(path, "w", encoding="utf-8", newline="\n") as a, open(path, "w", encoding="utf-8", newline="\n") as b:
                compat.lock(a)
                with self.assertRaises(BlockingIOError):
                    compat.lock(b, blocking=False)
                compat.unlock(a)
                compat.lock(b, blocking=False)
                compat.unlock(b)

    def test_worker_lock_detects_a_running_worker(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "project.yaml").write_text("name: t\n", encoding="utf-8")
            rt = Runtime(Project(d))
            self.assertFalse(jobs.worker_running(rt))
            held = jobs._worker_lock(rt)
            self.assertIsNotNone(held)
            try:
                self.assertTrue(jobs.worker_running(rt))
            finally:
                held.close()
            self.assertFalse(jobs.worker_running(rt))

    def test_runtime_lock_is_reentrant_across_calls(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "project.yaml").write_text("name: t\n", encoding="utf-8")
            rt = Runtime(Project(d))
            for _ in range(3):
                with rt.lock():
                    pass
            self.assertEqual([e["seq"] for e in (rt.emit("x", "director"), rt.emit("y", "director"))], [1, 2])


class WindowsLocks(unittest.TestCase):
    def setUp(self):
        self.fake = FakeMsvcrt()
        self.patches = windows() + [mock.patch.object(compat, "msvcrt", self.fake, create=True)]
        for p in self.patches:
            p.start()
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "lock"

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()

    def test_lock_is_one_byte_at_offset_zero(self):
        with open(self.path, "w", encoding="utf-8", newline="\n") as f:
            f.write("xyz")
            compat.lock(f)
            self.assertEqual(f.tell(), 0)
            self.assertEqual(self.fake.calls[-1], (f.fileno(), FakeMsvcrt.LK_NBLCK, 1))
            compat.unlock(f)
            self.assertEqual(self.fake.calls[-1], (f.fileno(), FakeMsvcrt.LK_UNLCK, 1))

    def test_non_blocking_raises_blocking_io_error(self):
        with open(self.path, "w", encoding="utf-8", newline="\n") as a, open(self.path, "w", encoding="utf-8", newline="\n") as b:
            compat.lock(a)
            with self.assertRaises(BlockingIOError):
                compat.lock(b, blocking=False)
            compat.unlock(a)
            compat.lock(b, blocking=False)

    def test_blocking_waits_until_free(self):
        self.fake.busy_tries = 3
        with open(self.path, "w", encoding="utf-8", newline="\n") as f, mock.patch.object(compat.time, "sleep") as sleep:
            compat.lock(f)
        self.assertEqual(sleep.call_count, 3)
        self.assertEqual(len(self.fake.held), 1)

    def test_runtime_and_worker_lock_use_it(self):
        (Path(self.tmp.name) / "project.yaml").write_text("name: t\n", encoding="utf-8")
        rt = Runtime(Project(self.tmp.name))
        with rt.lock():
            self.assertEqual(len(self.fake.held), 1)
        self.assertEqual(self.fake.held, set())
        held = jobs._worker_lock(rt)
        self.assertTrue(jobs.worker_running(rt))
        compat.unlock(held)
        held.close()
        self.assertFalse(jobs.worker_running(rt))


class Replace(unittest.TestCase):
    def test_windows_retries_while_a_reader_holds_the_target(self):
        real = os.replace
        fails = {"n": 2}

        def flaky(src, dst):
            if fails["n"]:
                fails["n"] -= 1
                raise PermissionError(13, "in use")
            return real(src, dst)

        with tempfile.TemporaryDirectory() as d:
            src, dst = Path(d, "a.tmp"), Path(d, "a")
            src.write_text("new", encoding="utf-8")
            dst.write_text("old", encoding="utf-8")
            with mock.patch.object(compat, "WINDOWS", True), mock.patch.object(compat.os, "replace", flaky), \
                 mock.patch.object(compat.time, "sleep"):
                compat.replace(src, dst)
            self.assertEqual(dst.read_text(encoding="utf-8"), "new")

    def test_posix_is_plain_os_replace(self):
        with mock.patch.object(compat, "WINDOWS", False), mock.patch.object(compat.os, "replace") as rep:
            compat.replace("a", "b")
        rep.assert_called_once_with("a", "b")


class Processes(unittest.TestCase):
    @unittest.skipIf(os.name == "nt", "POSIX path")
    def test_posix_group_is_a_new_session_and_killpg(self):
        self.assertEqual(compat.new_group(), {"start_new_session": True})
        proc = mock.Mock(pid=4242)
        with mock.patch.object(compat.os, "killpg", create=True) as killpg:
            compat.terminate_group(proc)
        killpg.assert_called_once_with(4242, compat.signal.SIGTERM)

    def test_windows_group_flags(self):
        with mock.patch.object(compat, "WINDOWS", True), \
             mock.patch.object(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200, create=True), \
             mock.patch.object(subprocess, "CREATE_NO_WINDOW", 0x08000000, create=True):
            self.assertEqual(compat.new_group(), {"creationflags": 0x200 | 0x08000000})

    def test_windows_terminate_kills_the_tree_with_taskkill(self):
        proc = mock.Mock(pid=77)
        ps = windows()
        for p in ps:
            p.start()
        try:
            with mock.patch.object(compat.subprocess, "run", return_value=mock.Mock(returncode=0)) as run:
                compat.terminate_group(proc)
            self.assertEqual(run.call_args.args[0], ["taskkill", "/PID", "77", "/T", "/F"])
            proc.kill.assert_not_called()
            with mock.patch.object(compat.subprocess, "run", side_effect=FileNotFoundError):
                compat.terminate_group(proc)
            proc.kill.assert_called_once()
        finally:
            for p in reversed(ps):
                p.stop()

    def test_job_cancel_goes_through_terminate_group(self):
        src = Path(jobs.__file__).read_text(encoding="utf-8")
        self.assertIn("compat.terminate_group(proc)", src)
        self.assertNotIn("killpg", src)
        self.assertNotIn("fcntl", src)

    def test_windows_process_table_and_stop_blender(self):
        table = [
            {"ProcessId": 10, "ExecutablePath": r"C:\Program Files\Blender Foundation\Blender 4.2\blender.exe",
             "CommandLine": r'"C:\Program Files\Blender Foundation\Blender 4.2\blender.exe" -b --factory-startup set.blend'},
            {"ProcessId": 11, "ExecutablePath": r"C:\Program Files\Blender Foundation\Blender 4.2\blender.exe",
             "CommandLine": r'"C:\Program Files\Blender Foundation\Blender 4.2\blender.exe" edit.blend'},
            {"ProcessId": 12, "ExecutablePath": None, "CommandLine": None},
        ]
        ps = windows()
        for p in ps:
            p.start()
        try:
            with mock.patch.object(compat.subprocess, "run", return_value=mock.Mock(stdout=json.dumps(table))):
                rows = compat.processes()
            self.assertEqual(rows[0][0], "10")
            self.assertEqual(compat.program_name(rows[0][1][0]), "blender")
            self.assertIn("-b", rows[0][1])
            with mock.patch.object(compat, "processes", return_value=rows), \
                 mock.patch.object(stop.os, "kill") as kill:
                msg = stop.blender()
            kill.assert_called_once_with(10, stop.signal.SIGTERM)
            self.assertIn("10", msg)
            with mock.patch.object(compat.subprocess, "run", side_effect=FileNotFoundError):
                self.assertEqual(compat.processes(), [])
        finally:
            for p in reversed(ps):
                p.stop()

    @unittest.skipIf(os.name == "nt", "POSIX path")
    def test_posix_stop_blender_reads_ps(self):
        out = "  5 /usr/bin/blender -b set.blend\n  6 /usr/bin/blender edit.blend\n  7 python worker\n"
        with mock.patch.object(compat.subprocess, "run", return_value=mock.Mock(stdout=out)) as run, \
             mock.patch.object(stop.os, "kill") as kill:
            stop.blender()
        self.assertEqual(run.call_args.args[0], ["ps", "-eo", "pid=,args="])
        kill.assert_called_once_with(5, stop.signal.SIGTERM)


class Discovery(unittest.TestCase):
    def test_venv_python(self):
        with mock.patch.object(compat, "WINDOWS", False):
            self.assertEqual(compat.venv_python("v"), Path("v") / "bin" / "python")
        with mock.patch.object(compat, "WINDOWS", True):
            self.assertEqual(compat.venv_python("v"), Path("v") / "Scripts" / "python.exe")

    def test_blender_env_then_path_then_program_files(self):
        with tempfile.TemporaryDirectory() as d:
            for v in ("4.2", "4.10", "3.6"):
                exe = Path(d, "Blender Foundation", f"Blender {v}", "blender.exe")
                exe.parent.mkdir(parents=True)
                exe.write_bytes(b"")
            env = {"ProgramFiles": d, "COOKER_BLENDER": ""}
            with mock.patch.dict(os.environ, env), mock.patch.object(compat.shutil, "which", return_value=None):
                with mock.patch.object(compat, "WINDOWS", True):
                    self.assertTrue(compat.find_blender().endswith(str(Path("Blender 4.10", "blender.exe"))))
                with mock.patch.object(compat, "WINDOWS", False):
                    self.assertEqual(compat.find_blender(), "")
            with mock.patch.dict(os.environ, {"COOKER_BLENDER": "/opt/b/blender"}):
                self.assertEqual(compat.find_blender(), "/opt/b/blender")
            with mock.patch.dict(os.environ, {"COOKER_BLENDER": ""}), \
                 mock.patch.object(compat.shutil, "which", return_value="/usr/bin/blender"):
                self.assertEqual(compat.find_blender(), "/usr/bin/blender")

    def test_lmms_program_files_only_on_windows(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "LMMS").mkdir()
            Path(d, "LMMS", "lmms.exe").write_bytes(b"")
            with mock.patch.dict(os.environ, {"ProgramFiles": d}):
                with mock.patch.object(compat, "WINDOWS", True):
                    self.assertEqual(compat.find_lmms(), str(Path(d, "LMMS", "lmms.exe")))
                with mock.patch.object(compat, "WINDOWS", False):
                    self.assertIsNone(compat.find_lmms())

    def test_cooker_ffmpeg_goes_first_on_path(self):
        with tempfile.TemporaryDirectory() as d:
            exe = Path(d, "ffmpeg.exe" if os.name == "nt" else "ffmpeg")
            exe.write_bytes(b"")
            with mock.patch.dict(os.environ, {"COOKER_FFMPEG": str(exe), "PATH": "elsewhere"}):
                compat.add_tool_dirs()
                self.assertEqual(os.environ["PATH"].split(os.pathsep)[0], d)
                compat.add_tool_dirs()
                self.assertEqual(os.environ["PATH"].count(d), 1)

    def test_windows_ffmpeg_from_winget_links(self):
        with tempfile.TemporaryDirectory() as d:
            links = Path(d, "Microsoft", "WinGet", "Links")
            links.mkdir(parents=True)
            (links / "ffmpeg.exe").write_bytes(b"")
            with mock.patch.dict(os.environ, {"LOCALAPPDATA": d, "PATH": "elsewhere"}), \
                 mock.patch.dict(os.environ, {"COOKER_FFMPEG": ""}), \
                 mock.patch.object(compat, "WINDOWS", True), \
                 mock.patch.object(compat.shutil, "which", return_value=None):
                os.environ.pop("COOKER_FFMPEG")
                compat.add_tool_dirs()
                self.assertEqual(os.environ["PATH"].split(os.pathsep)[0], str(links))

    def test_posix_without_override_leaves_path_alone(self):
        with mock.patch.dict(os.environ, {"PATH": "a"}), mock.patch.object(compat, "WINDOWS", False):
            os.environ.pop("COOKER_FFMPEG", None)
            compat.add_tool_dirs()
            self.assertEqual(os.environ["PATH"], "a")


class Fonts(unittest.TestCase):
    def test_linux_keeps_dejavu_first(self):
        with mock.patch.object(compat, "WINDOWS", False):
            f = compat.fonts()
        self.assertEqual(f[0], "/usr/share/fonts/TTF/DejaVuSans.ttf")
        self.assertFalse(any("arial.ttf" == Path(x).name for x in f))

    def test_windows_adds_the_fonts_folder(self):
        with mock.patch.object(compat, "WINDOWS", True), mock.patch.dict(os.environ, {"WINDIR": r"C:\Windows"}):
            names = [Path(x).name for x in compat.fonts()]
        self.assertEqual(names[1:3], ["arial.ttf", "segoeui.ttf"])

    def test_sheet_falls_back_to_pil_default(self):
        with mock.patch.object(sheets, "FONTS", ["/nonexistent/a.ttf", "/nonexistent/b.ttf"]):
            self.assertIsNotNone(sheets._font(20))
        with tempfile.TemporaryDirectory() as d:
            from PIL import Image
            im = Path(d, "a.png")
            Image.new("RGB", (32, 18), (90, 90, 90)).save(im)
            with mock.patch.object(sheets, "FONTS", ["/nonexistent/a.ttf"]):
                out = sheets.grid([("row", [(im, "cap")])], Path(d, "sheet.png"), title="t", cell_w=64)
            self.assertTrue(Path(out).is_file())


class Paths(unittest.TestCase):
    def test_rel_uses_forward_slashes(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "project.yaml").write_text("name: t\n", encoding="utf-8")
            p = Project(d)
            f = Path(d, "shots", "1.01", "stills", "a.png")
            f.parent.mkdir(parents=True)
            f.write_bytes(b"")
            self.assertEqual(p.rel(f), "shots/1.01/stills/a.png")
            self.assertEqual(p.rel(Path("shots", "1.01", "stills", "a.png")), "shots/1.01/stills/a.png")

    def test_utf8_helpers_are_no_ops_on_posix(self):
        with mock.patch.object(compat, "WINDOWS", False):
            self.assertEqual(compat.child_env(), {})
            compat.utf8_stdio()
        with mock.patch.object(compat, "WINDOWS", True):
            self.assertEqual(compat.child_env()["PYTHONUTF8"], "1")


if __name__ == "__main__":
    unittest.main()
