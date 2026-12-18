#!/usr/bin/env python3

# Contest Management System - http://cms-dev.github.io/
# Copyright © 2010-2015 Giovanni Mascellani <mascellani@poisson.phc.unipi.it>
# Copyright © 2010-2018 Stefano Maggiolo <s.maggiolo@gmail.com>
# Copyright © 2010-2012 Matteo Boscariol <boscarim@hotmail.com>
# Copyright © 2012-2014 Luca Wehrstedt <luca.wehrstedt@gmail.com>
# Copyright © 2017 Myungwoo Chun <mc.tamaki@gmail.com>
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as
# published by the Free Software Foundation, either version 3 of the
# License, or (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU Affero General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with this program.  If not, see <http://www.gnu.org/licenses/>.

"""Tests for the BatchDir task type."""

import io
import os
import stat
import tarfile
import unittest
from unittest.mock import ANY, MagicMock, call, patch

from cms import config
from cms.db import File, Manager, Executable
from cms.grading.Job import CompilationJob, EvaluationJob
from cms.grading.tasktypes.BatchDir import BatchDir
from cmstestsuite.unit_tests.grading.steps.fakesandbox import FakeSandbox
from cmstestsuite.unit_tests.grading.tasktypes.tasktypetestutils import \
    COMPILATION_COMMAND_1, LANG_1, STATS_OK, TEXT, \
    TaskTypeTestMixin, fake_compilation_commands


FILE_FOO_L1 = File(digest="digest of foo.l1", filename="foo.%l")
GRADER_L1 = Manager(digest="digest of grader.l1", filename="grader.l1")
HEADER_L1 = Manager(digest="digest of grader.hl1", filename="graderl.hl1")
EXE_FOO = Executable(digest="digest of foo", filename="foo")


def make_tar_gz(files: dict) -> bytes:
    """Pack a dict of {relative path: content} into a tar.gz archive.

    files: maps a relative path to the bytes content of that file.

    return: the bytes of the resulting tar.gz archive.

    """
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for relpath, content in files.items():
            info = tarfile.TarInfo(name=relpath)
            info.size = len(content)
            tar.addfile(info, io.BytesIO(content))
    return buf.getvalue()


class FakeFileCacher:
    """A minimal fake file cacher, storing file contents in memory."""

    def __init__(self):
        self._files = {}
        self._next_digest = 0

    def put_file_content(self, content: bytes, description: str = "") -> str:
        digest = "digest%d" % self._next_digest
        self._next_digest += 1
        self._files[digest] = content
        return digest

    def put_file_content_at(self, digest: str, content: bytes):
        """Register content under a caller-chosen digest (e.g. to match
        a File/Manager/Executable db object already referencing it).

        """
        self._files[digest] = content

    def put_file_from_fobj(self, fobj, description: str = "") -> str:
        return self.put_file_content(fobj.read(), description)

    def get_file(self, digest: str):
        return io.BytesIO(self._files[digest])

    def get_file_to_fobj(self, digest: str, dst):
        dst.write(self._files[digest])


class TestGetCompilationCommands(TaskTypeTestMixin, unittest.TestCase):
    """Tests for get_compilation_commands()."""

    def setUp(self):
        super().setUp()
        self.setUpMocks("BatchDir")
        self.languages.update({LANG_1})

    def test_alone(self):
        tt = BatchDir(["alone", ""])
        cc = tt.get_compilation_commands(["foo.%l"])
        self.assertEqual(cc, {
            "L1": fake_compilation_commands(
                COMPILATION_COMMAND_1, ["foo.l1"], "foo"),
        })

    def test_grader(self):
        tt = BatchDir(["grader", ""])
        cc = tt.get_compilation_commands(["foo.%l"])
        self.assertEqual(cc, {
            "L1": fake_compilation_commands(
                COMPILATION_COMMAND_1, ["foo.l1", "grader.l1"], "foo"),
        })


class TestCompile(TaskTypeTestMixin, unittest.TestCase):
    """Tests for compile().

    compile() is unchanged from Batch, so these tests mirror
    BatchTest.py's TestCompile.

    """

    def setUp(self):
        super().setUp()
        self.setUpMocks("BatchDir")
        self.languages.update({LANG_1})
        self.file_cacher = MagicMock()

    @staticmethod
    def job(files=None, managers=None):
        files = files if files is not None else {}
        managers = managers if managers is not None else {}
        return CompilationJob(language="L1", files=files, managers=managers)

    def prepare(self, parameters, files=None, managers=None,
                compilation_step_return_value=(True, True, TEXT, STATS_OK)):
        tt = BatchDir(parameters)
        job = self.job(files, managers)
        if compilation_step_return_value is not None:
            self.compilation_step.return_value = compilation_step_return_value
        return tt, job

    def assertResultsInJob(self, job):
        if self.compilation_step.called:
            success, compilation_success, text, plus = \
                self.compilation_step.return_value
        else:
            success, compilation_success, text, plus = False, None, None, None
        self.assertEqual(job.success, success)
        self.assertEqual(job.compilation_success, compilation_success)
        self.assertEqual(job.text, text)
        self.assertEqual(job.plus, plus)

    def test_alone_success(self):
        tt, job = self.prepare(["alone", ""], {"foo.%l": FILE_FOO_L1})
        sandbox = self.expect_sandbox()
        sandbox.get_file_to_storage.return_value = "exe_digest"

        tt.compile(job, self.file_cacher)

        self.Sandbox.assert_called_once_with(
            0, self.file_cacher.service.shard, name="compile")
        sandbox.create_file_from_storage.assert_has_calls(
            [call("foo.l1", "digest of foo.l1", self.file_cacher)],
            any_order=True)
        self.assertEqual(sandbox.create_file_from_storage.call_count, 1)
        self.compilation_step.assert_called_once_with(
            sandbox, fake_compilation_commands(
                COMPILATION_COMMAND_1, ["foo.l1"], "foo"))
        self.assertResultsInJob(job)
        sandbox.get_file_to_storage.assert_called_once_with(
            "foo", self.file_cacher, ANY)
        sandbox.cleanup.assert_called_once_with(delete=True)

    def test_alone_failure_missing_file(self):
        tt, job = self.prepare(["alone", ""], {})

        tt.compile(job, self.file_cacher)

        self.compilation_step.assert_not_called()
        self.assertResultsInJob(job)

    def test_grader_success(self):
        tt, job = self.prepare(["grader", ""],
                               files={"foo.%l": FILE_FOO_L1},
                               managers={"grader.l1": GRADER_L1,
                                         "grader.hl1": HEADER_L1})
        sandbox = self.expect_sandbox()
        sandbox.get_file_to_storage.return_value = "exe_digest"

        tt.compile(job, self.file_cacher)

        sandbox.create_file_from_storage.assert_has_calls([
            call("foo.l1", "digest of foo.l1", self.file_cacher),
            call("grader.l1", "digest of grader.l1", self.file_cacher),
            call("grader.hl1", "digest of grader.hl1", self.file_cacher),
        ], any_order=True)
        self.assertEqual(sandbox.create_file_from_storage.call_count, 3)
        self.assertResultsInJob(job)
        sandbox.cleanup.assert_called_once_with(delete=True)

    def test_grader_failure_missing_grader(self):
        tt, job = self.prepare(["grader", ""], files={"foo.%l": FILE_FOO_L1})

        tt.compile(job, self.file_cacher)

        self.compilation_step.assert_not_called()
        self.assertResultsInJob(job)


class TestEvaluate(unittest.TestCase):
    """Tests for evaluate().

    Unlike Batch, evaluate() does real tarfile/filesystem work, so these
    tests use a real (but execution-faked) sandbox and a real, in-memory
    file cacher, instead of mocking everything away.

    """

    def setUp(self):
        self.file_cacher = FakeFileCacher()
        self.file_cacher.put_file_content_at(
            EXE_FOO.digest, b"fake executable content")
        patcher = patch("cms.grading.tasktypes.BatchDir.LANGUAGES", {LANG_1})
        self.addCleanup(patcher.stop)
        patcher.start()
        patcher = patch("cms.grading.tasktypes.BatchDir.get_language",
                        return_value=LANG_1)
        self.addCleanup(patcher.stop)
        patcher.start()

        self.sandbox = FakeSandbox(0)
        self.addCleanup(self.sandbox.cleanup)
        patcher = patch("cms.grading.tasktypes.BatchDir.create_sandbox",
                        return_value=self.sandbox)
        self.addCleanup(patcher.stop)
        patcher.start()

    def write_submission_file(self, path: str, content: bytes):
        """Simulate the submission having created a file in the sandbox.

        path: path of the file to create, relative to the sandbox's
            working directory.
        content: content of the file.

        """
        full_path = self.sandbox.relative_path(path)
        os.makedirs(os.path.dirname(full_path), exist_ok=True)
        with open(full_path, "wb") as f:
            f.write(content)

    def make_job(self, input_files: dict, output_files: dict):
        input_digest = self.file_cacher.put_file_content(
            make_tar_gz(input_files))
        output_digest = self.file_cacher.put_file_content(
            make_tar_gz(output_files))
        return EvaluationJob(
            language="L1",
            input=input_digest,
            output=output_digest,
            time_limit=2.5,
            memory_limit=123 * 1024 * 1024,
            executables={"foo": EXE_FOO},
            multithreaded_sandbox=True)

    def test_success(self):
        tt = BatchDir(["alone", "out"])
        job = self.make_job(
            input_files={"input.txt": b"hello\n"},
            output_files={"out/sub/a.txt": b"hi\n"})
        self.sandbox.fake_execute_data(
            True, None, b"", 0.1, 0.1, 1000, "OK")
        # Simulate the submission having created the expected output.
        self.write_submission_file("out/sub/a.txt", b"hi\n")

        tt.evaluate(job, self.file_cacher)

        self.assertTrue(job.success)
        self.assertEqual(job.outcome, "1.0")
        # The original input file must still be there, untouched. We check
        # the real filesystem since FakeSandbox.file_exists() only looks at
        # its own fake file dict, not at the extracted archive.
        self.assertTrue(
            os.path.exists(self.sandbox.relative_path("input.txt")))

    def test_wrong_output(self):
        tt = BatchDir(["alone", "out"])
        job = self.make_job(
            input_files={"input.txt": b"hello\n"},
            output_files={"out/a.txt": b"hi\n"})
        self.sandbox.fake_execute_data(
            True, None, b"", 0.1, 0.1, 1000, "OK")
        self.write_submission_file("out/a.txt", b"bye\n")

        tt.evaluate(job, self.file_cacher)

        self.assertTrue(job.success)
        self.assertEqual(job.outcome, "0.0")
        self.assertEqual(job.admin_text, "differs: out/a.txt")

    def test_missing_output(self):
        tt = BatchDir(["alone", "out"])
        job = self.make_job(
            input_files={"input.txt": b"hello\n"},
            output_files={"out/a.txt": b"hi\n"})
        self.sandbox.fake_execute_data(
            True, None, b"", 0.1, 0.1, 1000, "OK")
        # The submission does not create out/a.txt at all.

        tt.evaluate(job, self.file_cacher)

        self.assertTrue(job.success)
        self.assertEqual(job.outcome, "0.0")
        self.assertIn("missing", job.admin_text)

    def test_extra_output(self):
        tt = BatchDir(["alone", "out"])
        job = self.make_job(
            input_files={"input.txt": b"hello\n"},
            output_files={"out/a.txt": b"hi\n"})
        self.sandbox.fake_execute_data(
            True, None, b"", 0.1, 0.1, 1000, "OK")
        self.write_submission_file("out/a.txt", b"hi\n")
        # The submission also writes a file that the correct output
        # doesn't have.
        self.write_submission_file("out/b.txt", b"extra\n")

        tt.evaluate(job, self.file_cacher)

        self.assertTrue(job.success)
        self.assertEqual(job.outcome, "0.0")
        self.assertIn("extra", job.admin_text)

    def test_multiple_output_paths(self):
        tt = BatchDir(["alone", "out/,log.txt"])
        job = self.make_job(
            input_files={"input.txt": b"hello\n"},
            output_files={"out/a.txt": b"hi\n", "log.txt": b"log\n"})
        self.sandbox.fake_execute_data(
            True, None, b"", 0.1, 0.1, 1000, "OK")
        self.write_submission_file("out/a.txt", b"hi\n")
        self.write_submission_file("log.txt", b"log\n")

        tt.evaluate(job, self.file_cacher)

        self.assertTrue(job.success)
        self.assertEqual(job.outcome, "1.0")

    def test_file_outside_output_paths_ignored(self):
        tt = BatchDir(["alone", "out"])
        job = self.make_job(
            input_files={"input.txt": b"hello\n"},
            output_files={"out/a.txt": b"hi\n"})
        self.sandbox.fake_execute_data(
            True, None, b"", 0.1, 0.1, 1000, "OK")
        self.write_submission_file("out/a.txt", b"hi\n")
        # Written outside any configured output path: must not affect
        # the outcome.
        self.write_submission_file("scratch.txt", b"junk\n")

        tt.evaluate(job, self.file_cacher)

        self.assertTrue(job.success)
        self.assertEqual(job.outcome, "1.0")

    def test_symlink_output_ignored(self):
        tt = BatchDir(["alone", "out"])
        job = self.make_job(
            input_files={"input.txt": b"hello\n"},
            output_files={"out/a.txt": b"hello\n"})
        self.sandbox.fake_execute_data(
            True, None, b"", 0.1, 0.1, 1000, "OK")
        # A link to a file with the right content still counts as missing.
        os.mkdir(self.sandbox.relative_path("out"))
        os.symlink("../input.txt", self.sandbox.relative_path("out/a.txt"))

        tt.evaluate(job, self.file_cacher)

        self.assertTrue(job.success)
        self.assertEqual(job.outcome, "0.0")
        self.assertIn("missing", job.admin_text)

    def test_output_path_through_symlink_ignored(self):
        tt = BatchDir(["alone", "out/a.txt"])
        job = self.make_job(
            input_files={"input.txt": b"hello\n"},
            output_files={"out/a.txt": b"hi\n"})
        self.sandbox.fake_execute_data(
            True, None, b"", 0.1, 0.1, 1000, "OK")
        # The file is reachable as out/a.txt only through a linked
        # directory.
        self.write_submission_file("elsewhere/a.txt", b"hi\n")
        os.symlink("elsewhere", self.sandbox.relative_path("out"))

        tt.evaluate(job, self.file_cacher)

        self.assertTrue(job.success)
        self.assertEqual(job.outcome, "0.0")

    def test_fifo_output_ignored(self):
        tt = BatchDir(["alone", "out"])
        job = self.make_job(
            input_files={"input.txt": b"hello\n"},
            output_files={"out/a.txt": b"hi\n"})
        self.sandbox.fake_execute_data(
            True, None, b"", 0.1, 0.1, 1000, "OK")
        self.write_submission_file("out/a.txt", b"hi\n")
        # Opening this would block forever.
        os.mkfifo(self.sandbox.relative_path("out/p"))

        tt.evaluate(job, self.file_cacher)

        self.assertTrue(job.success)
        self.assertEqual(job.outcome, "1.0")

    def test_input_path_traversal_rejected(self):
        tt = BatchDir(["alone", "out"])
        job = self.make_job(
            input_files={"../escape.txt": b"evil\n"},
            output_files={"out/a.txt": b"hi\n"})

        tt.evaluate(job, self.file_cacher)

        self.assertFalse(job.success)
        self.assertFalse(
            os.path.exists(self.sandbox.relative_path("../escape.txt")))

    def test_input_too_large_rejected(self):
        tt = BatchDir(["alone", "out"])
        job = self.make_job(
            input_files={"input.txt": b"x" * 2048},
            output_files={"out/a.txt": b"hi\n"})

        with patch.object(config.sandbox, "max_file_size", 1):
            tt.evaluate(job, self.file_cacher)

        self.assertFalse(job.success)
        self.assertFalse(
            os.path.exists(self.sandbox.relative_path("input.txt")))

    def test_input_not_tar_gz_user_test(self):
        # Bad user test input. It's the user's fault.
        tt = BatchDir(["alone", "out"])
        job = self.make_job(
            input_files={"input.txt": b"hello\n"},
            output_files={"out/a.txt": b"hi\n"})
        job.input = self.file_cacher.put_file_content(b"-5 12\n")
        job.only_execution = True

        tt.evaluate(job, self.file_cacher)

        self.assertTrue(job.success)
        self.assertEqual(job.outcome, "0.0")
        self.assertEqual(job.text, ["Input is not a valid .tar.gz archive"])
        self.assertEqual(job.plus, {})

    def test_output_not_tar_gz(self):
        # Bad expected output. It's the admins' fault.
        tt = BatchDir(["alone", "out"])
        job = self.make_job(
            input_files={"input.txt": b"hello\n"},
            output_files={"out/a.txt": b"hi\n"})
        job.output = self.file_cacher.put_file_content(b"hi\n")
        self.sandbox.fake_execute_data(
            True, None, b"", 0.1, 0.1, 1000, "OK")
        self.write_submission_file("out/a.txt", b"hi\n")

        tt.evaluate(job, self.file_cacher)

        self.assertFalse(job.success)
        self.assertIsNone(job.outcome)

    def test_input_subdirectories_writable(self):
        tt = BatchDir(["alone", "out"])
        job = self.make_job(
            input_files={"data/sub/x.txt": b"x\n"},
            output_files={"out/a.txt": b"hi\n"})
        self.sandbox.fake_execute_data(
            True, None, b"", 0.1, 0.1, 1000, "OK")

        tt.evaluate(job, self.file_cacher)

        for path in ["data", "data/sub", "data/sub/x.txt"]:
            mode = os.stat(self.sandbox.relative_path(path)).st_mode
            self.assertEqual(stat.S_IMODE(mode), 0o777)

    def test_get_output(self):
        tt = BatchDir(["alone", "out"])
        job = self.make_job(
            input_files={"input.txt": b"hello\n"},
            output_files={"out/a.txt": b"hi\n"})
        job.get_output = True
        self.sandbox.fake_execute_data(
            True, None, b"", 0.1, 0.1, 1000, "OK")
        self.write_submission_file("out/a.txt", b"hi\n")

        tt.evaluate(job, self.file_cacher)

        # The output is still evaluated as usual, and in addition the
        # packed user output is stored.
        self.assertEqual(job.outcome, "1.0")
        self.assertIsNotNone(job.user_output)
        with self.file_cacher.get_file(job.user_output) as fobj:
            with tarfile.open(fileobj=fobj, mode="r:gz") as tar:
                member = tar.extractfile("out/a.txt")
                self.assertEqual(member.read(), b"hi\n")

    def test_only_execution(self):
        tt = BatchDir(["alone", "out"])
        job = self.make_job(
            input_files={"input.txt": b"hello\n"},
            output_files={"out/a.txt": b"hi\n"})
        job.only_execution = True
        self.sandbox.fake_execute_data(
            True, None, b"", 0.1, 0.1, 1000, "OK")
        # The submission does not create out/a.txt; this doesn't matter,
        # since with only_execution the output isn't compared at all.

        with patch.object(tt, "_directory_diff_step") as diff_step:
            tt.evaluate(job, self.file_cacher)

        diff_step.assert_not_called()
        self.assertTrue(job.success)
        self.assertEqual(job.outcome, "0.0")

    def test_evaluation_step_sandbox_failure(self):
        tt = BatchDir(["alone", "out"])
        job = self.make_job(
            input_files={"input.txt": b"hello\n"},
            output_files={"out/a.txt": b"hi\n"})
        self.sandbox.fake_execute_data(
            False, None, b"", None, None, None, "XX")

        tt.evaluate(job, self.file_cacher)

        self.assertFalse(job.success)

    def test_contestant_runtime_error(self):
        tt = BatchDir(["alone", "out"])
        job = self.make_job(
            input_files={"input.txt": b"hello\n"},
            output_files={"out/a.txt": b"hi\n"})
        self.sandbox.fake_execute_data(
            True, None, b"", 0.1, 0.1, 1000, "RE")

        tt.evaluate(job, self.file_cacher)

        self.assertTrue(job.success)
        self.assertEqual(job.outcome, "0.0")


if __name__ == "__main__":
    unittest.main()
