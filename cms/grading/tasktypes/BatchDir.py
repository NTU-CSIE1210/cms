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

from collections.abc import Iterable
import filecmp
import gzip
import logging
import os
import tarfile
import tempfile
import zlib

from cms import config
from cms.db import Executable
from cms.db.filecacher import FileCacher
from cms.grading.Job import CompilationJob, EvaluationJob
from cms.grading.ParameterTypes import ParameterTypeChoice, ParameterTypeString
from cms.grading.language import Language
from cms.grading.languagemanager import LANGUAGES, get_language
from cms.grading.steps import EVALUATION_MESSAGES, compilation_step, \
    evaluation_step, human_evaluation_message
from . import TaskType, \
    check_executables_number, check_files_number, check_manager_present, \
    create_sandbox, delete_sandbox, is_manager_for_compilation


logger = logging.getLogger(__name__)


# Dummy function to mark translatable string.
def N_(message):
    return message


class BatchDir(TaskType):
    """Task type class for a unique standalone submission source, where
    the submission is free to read and write any file in its working
    directory.

    Parameters needs to be a list of two elements.

    The first element is 'grader' or 'alone': in the first
    case, the source file is to be compiled with a provided piece of
    software ('grader'); in the other by itself.

    The second element is a comma-separated list of paths (relative to the
    working directory); after the submission runs, these paths are
    collected and compared against the expected output.

    Note: the first element is used only in the compilation step; the
    second only in the evaluation step.

    Unlike Batch, the testcase's input and the expected output are
    tar.gz archives of a directory tree, not single files: the input
    archive is extracted into the working directory before running the
    submission, and after it runs the regular files under the output
    paths are compared against the expected output, file by file.
    """
    # Basename of the grader, used in the manager filename and as the main
    # class in languages that require us to specify it.
    GRADER_BASENAME = "grader"
    # Maximum number of entries in an input or output archive.
    MAX_ARCHIVE_MEMBERS = 10000
    # Errors raised by _extract_archive on a bad archive.
    ARCHIVE_ERRORS = (tarfile.TarError, gzip.BadGzipFile, zlib.error,
                      EOFError, ValueError)

    # Constants used in the parameter definition.
    COMPILATION_ALONE = "alone"
    COMPILATION_GRADER = "grader"

    # Other constants to specify the task type behaviour and parameters.
    ALLOW_PARTIAL_SUBMISSION = False

    _COMPILATION = ParameterTypeChoice(
        "Compilation",
        "compilation",
        "",
        {COMPILATION_ALONE: "Submissions are self-sufficient",
         COMPILATION_GRADER: "Submissions are compiled with a grader"})

    _OUTPUT_PATHS = ParameterTypeString(
        "Output paths (comma-separated, relative to the working directory)",
        "output_paths",
        "")

    ACCEPTED_PARAMETERS = [_COMPILATION, _OUTPUT_PATHS]

    @property
    def name(self) -> str:
        """See TaskType.name."""
        return "BatchDir"

    def __init__(self, parameters):
        super().__init__(parameters)

        # Data in the parameters.
        self.compilation: str
        self.output_paths: list[str]
        self.compilation = self.parameters[0]
        self.output_paths = [
            path.strip()
            for path in self.parameters[1].split(",")
            if path.strip() != ""
        ]

    def get_compilation_commands(self, submission_format):
        """See TaskType.get_compilation_commands."""
        codenames_to_compile = []
        if self._uses_grader():
            codenames_to_compile.append(self.GRADER_BASENAME + ".%l")
        # For regular batch, all parts of the submission format end with %l.
        # For batch+output only, some might not.
        codenames_to_compile.extend(
            [x for x in submission_format if x.endswith('.%l')])
        res = dict()
        for language in LANGUAGES:
            source_ext = language.source_extension
            executable_filename = self._executable_filename(submission_format,
                                                            language)
            res[language.name] = language.get_compilation_commands(
                [codename.replace(".%l", source_ext)
                 for codename in codenames_to_compile],
                executable_filename)
        return res

    def get_user_managers(self):
        """See TaskType.get_user_managers."""
        # In case the task uses a grader, we let the user provide their own
        # grader (which is usually a simplified grader provided by the admins).
        if self._uses_grader():
            return [self.GRADER_BASENAME + ".%l"]
        else:
            return []

    def get_auto_managers(self):
        """See TaskType.get_auto_managers."""
        return []

    def _uses_grader(self) -> bool:
        return self.compilation == self.COMPILATION_GRADER

    @staticmethod
    def _executable_filename(codenames: Iterable[str], language: Language) -> str:
        """Return the chosen executable name computed from the codenames.

        codenames: submission format or codename of submitted files,
            may contain %l.
        language: the programming language of the submission.

        return: a deterministic executable name.

        """
        name = "_".join(sorted(codename.replace(".%l", "")
                               for codename in codenames if codename.endswith(".%l")))
        return name + language.executable_extension

    def _do_compile(self, job: CompilationJob, file_cacher: FileCacher):
        language = get_language(job.language)
        source_ext = language.source_extension

        # Create the list of filenames to be passed to the compiler. If we use
        # a grader, it needs to be in first position in the command line, and
        # we check that it exists.
        filenames_to_compile: list[str] = []
        filenames_and_digests_to_get: dict[str, str] = {}
        # The grader, that must have been provided (copy and add to
        # compilation).
        if self._uses_grader():
            grader_filename = self.GRADER_BASENAME + source_ext
            if not check_manager_present(job, grader_filename):
                return
            filenames_to_compile.append(grader_filename)
            filenames_and_digests_to_get[grader_filename] = \
                job.managers[grader_filename].digest
        # User's submitted file(s) (copy and add to compilation).
        for codename, file_ in job.files.items():
            if not codename.endswith(".%l"):
                continue
            filename = codename.replace(".%l", source_ext)
            filenames_to_compile.append(filename)
            filenames_and_digests_to_get[filename] = file_.digest
        # Any other useful manager (just copy).
        for filename, manager in job.managers.items():
            if is_manager_for_compilation(filename, language):
                filenames_and_digests_to_get[filename] = manager.digest

        # Prepare the compilation command.
        executable_filename = self._executable_filename(job.files.keys(),
                                                        language)
        commands = language.get_compilation_commands(
            filenames_to_compile, executable_filename)

        # Create the sandbox.
        sandbox = create_sandbox(0, file_cacher, name="compile")
        job.sandboxes.append(sandbox.get_root_path())

        # Copy required files in the sandbox (includes the grader if present).
        for filename, digest in filenames_and_digests_to_get.items():
            sandbox.create_file_from_storage(filename, digest, file_cacher)

        # Run the compilation.
        box_success, compilation_success, text, stats = \
            compilation_step(sandbox, commands)

        # Retrieve the compiled executables.
        job.success = box_success
        job.compilation_success = compilation_success
        job.text = text
        job.plus = stats
        if box_success and compilation_success:
            digest = sandbox.get_file_to_storage(
                executable_filename,
                file_cacher,
                "Executable %s for %s" % (executable_filename, job.info))
            job.executables[executable_filename] = \
                Executable(executable_filename, digest)

        # Cleanup.
        delete_sandbox(sandbox, job, file_cacher)

    def compile(self, job: CompilationJob, file_cacher: FileCacher):
        """See TaskType.compile."""
        if not check_files_number(job, 1, or_more=True):
            return

        self._do_compile(job, file_cacher)

    def _extract_archive(self, fobj, dest: str):
        """Extract a tar.gz archive into dest, accepting only regular
        files and directories inside dest, within size limits.

        In user tests the archive comes from the contestant, and this
        runs outside the sandbox, so its limits don't apply.

        raise (ValueError): if the archive is not acceptable.
        raise (tarfile.TarError, gzip.BadGzipFile, zlib.error, EOFError): if
            it is not a valid tar.gz.

        """
        with tarfile.open(fileobj=fobj, mode="r:gz") as tar:
            members = tar.getmembers()
            # config.sandbox.max_file_size is in KiB
            if len(members) > self.MAX_ARCHIVE_MEMBERS \
                    or sum(m.size for m in members) \
                    > config.sandbox.max_file_size * 1024:
                raise ValueError("Archive is too large")
            for member in members:
                name = os.path.normpath(member.name)
                if not (member.isfile() or member.isdir()) \
                        or os.path.isabs(name) \
                        or name.split(os.sep)[0] == "..":
                    raise ValueError(
                        "Unacceptable archive member %s" % member.name)
            tar.extractall(dest)

    def _list_files(self, root: str) -> set[str]:
        """Return the set of paths of the regular files under the output
        paths, relative to root.

        Links, special files and unreadable files are skipped, as they
        could point outside root, block or fail when opened.

        """
        def is_valid(file_path):
            return not os.path.islink(file_path) \
                and os.path.isfile(file_path) \
                and os.access(file_path, os.R_OK)

        root = os.path.realpath(root)
        files = set()
        for path in self.output_paths:
            full_path = os.path.normpath(os.path.join(root, path))
            # Skip the path if any of its components is a link.
            if os.path.realpath(full_path) != full_path:
                continue
            if is_valid(full_path):
                files.add(os.path.relpath(full_path, root))
            for dirpath, _, filenames in os.walk(full_path):
                for filename in filenames:
                    file_path = os.path.join(dirpath, filename)
                    if is_valid(file_path):
                        files.add(os.path.relpath(file_path, root))
        return files

    def _pack_output_paths(self, sandbox, file_cacher: FileCacher, info: str) -> str:
        """Pack the files under the output paths into a tar.gz archive,
        stored in the file cacher.

        sandbox: the sandbox the submission just ran in.
        file_cacher: the file cacher to use to store the archive.
        info: a description of the job, used for the storage description.

        return: the digest of the stored archive.

        """
        root = sandbox.relative_path(".")
        with tempfile.TemporaryFile() as archive_fobj:
            with tarfile.open(fileobj=archive_fobj, mode="w:gz") as archive:
                for rel_path in sorted(self._list_files(root)):
                    archive.add(os.path.join(root, rel_path), arcname=rel_path)
            archive_fobj.seek(0)
            return file_cacher.put_file_from_fobj(
                archive_fobj, "Output archive for %s" % info)

    def _directory_diff_step(
        self, file_cacher: FileCacher, user_dir: str, correct_output_digest: str
    ):
        """Compare the files under the output paths in user_dir against
        the expected output (a tar.gz archive), file by file, byte for
        byte.

        return: outcome (1.0 if both contain the same files with the same
            content, 0.0 otherwise), text, and admin_text.

        """
        with tempfile.TemporaryDirectory() as correct_dir:
            with file_cacher.get_file(correct_output_digest) as fobj:
                self._extract_archive(fobj, correct_dir)

            user_files = self._list_files(user_dir)
            correct_files = self._list_files(correct_dir)

            if user_files != correct_files:
                missing = ", ".join(sorted(correct_files - user_files)) or "none"
                extra = ", ".join(sorted(user_files - correct_files)) or "none"
                admin_text = "missing: %s; extra: %s" % (missing, extra)
                return 0.0, [EVALUATION_MESSAGES.get("wrong").message], \
                    admin_text

            for rel_path in sorted(correct_files):
                if not filecmp.cmp(os.path.join(user_dir, rel_path),
                                   os.path.join(correct_dir, rel_path),
                                   shallow=False):
                    return 0.0, [EVALUATION_MESSAGES.get("wrong").message], \
                        "differs: %s" % rel_path

            return 1.0, [EVALUATION_MESSAGES.get("success").message], None

    def evaluate(self, job: EvaluationJob, file_cacher: FileCacher):
        """See TaskType.evaluate."""
        if not check_executables_number(job, 1):
            return

        # Prepare the execution
        executable_filename = next(iter(job.executables.keys()))
        language = get_language(job.language)
        main = self.GRADER_BASENAME if self._uses_grader() \
            else os.path.splitext(executable_filename)[0]
        commands = language.get_evaluation_commands(
            executable_filename, main=main)

        # Create the sandbox
        sandbox = create_sandbox(0, file_cacher, name="evaluate")
        job.sandboxes.append(sandbox.get_root_path())

        # Put the executable into the sandbox
        sandbox.create_file_from_storage(
            executable_filename,
            job.executables[executable_filename].digest,
            file_cacher, executable=True)

        # Extract the testcase's input (a tar.gz archive) into the
        # sandbox's working directory.
        try:
            with file_cacher.get_file(job.input) as input_fobj:
                self._extract_archive(input_fobj, sandbox.relative_path("."))
        except self.ARCHIVE_ERRORS as error:
            # A bad user test input is reported to the contestant; a bad
            # testcase fails the job, for the admin to fix.
            if job.only_execution:
                job.success = True
                job.outcome = "0.0"
                job.text = [N_("Input is not a valid .tar.gz archive")]
                job.plus = {}
            else:
                logger.error("Invalid input archive: %s", error)
                job.success = False
            delete_sandbox(sandbox, job, file_cacher)
            return

        # Sandbox.allow_writing_all only covers the top level, but the
        # submission must be able to write in the subdirectories too.
        for dirpath, dirnames, filenames in os.walk(sandbox.relative_path(".")):
            for name in dirnames + filenames:
                path = os.path.join(dirpath, name)
                if not os.path.islink(path):
                    os.chmod(path, 0o777)

        # Actually perform the execution. The submission is free to
        # create, read, and write any file in the working directory.
        box_success, evaluation_success, stats = evaluation_step(
            sandbox,
            commands,
            job.time_limit,
            job.memory_limit,
            multiprocess=job.multithreaded_sandbox,
            allow_writing_all=True)

        outcome = None
        text = None
        admin_text = None

        # Error in the sandbox: nothing to do!
        if not box_success:
            pass

        # Contestant's error: the marks won't be good
        elif not evaluation_success:
            outcome = 0.0
            text = human_evaluation_message(stats)
            if job.get_output:
                job.user_output = None

        # Otherwise, collect the output paths and compare them.
        else:
            # If asked so, put the output into the storage.
            if job.get_output:
                job.user_output = self._pack_output_paths(
                    sandbox, file_cacher, job.info)

            # If just asked to execute, fill text and set dummy outcome.
            if job.only_execution:
                outcome = 0.0
                text = [N_("Execution completed successfully")]

            # Otherwise, compare the output against the expected one.
            else:
                try:
                    outcome, text, admin_text = self._directory_diff_step(
                        file_cacher, sandbox.relative_path("."), job.output)
                except self.ARCHIVE_ERRORS as error:
                    logger.error("Invalid output archive: %s", error)
                    box_success = False

        # Fill in the job with the results.
        job.success = box_success
        job.outcome = str(outcome) if outcome is not None else None
        job.text = text
        job.plus = stats
        job.admin_text = admin_text

        delete_sandbox(sandbox, job, file_cacher)
