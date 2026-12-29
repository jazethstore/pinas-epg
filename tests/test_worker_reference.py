import subprocess
import unittest
from unittest.mock import Mock

from scripts.worker_reference import published_reference


class WorkerReferenceTests(unittest.TestCase):
    def test_success_verifies_exact_validated_xml_without_fetch(self):
        git = Mock()
        self.assertEqual(
            published_reference("success", read_local=lambda: b"validated XML", git=git),
            (b"validated XML", "successful refresh XML"),
        )
        git.assert_not_called()

    def test_failed_refresh_verifies_published_main_not_unpublished_candidate(self):
        git = Mock(side_effect=[b"", b"published XML"])
        read_local = Mock(return_value=b"unpublished candidate")
        self.assertEqual(
            published_reference("failure", read_local=read_local, git=git),
            (b"published XML", "published main XML after unsuccessful refresh"),
        )
        read_local.assert_not_called()
        self.assertEqual(git.call_args_list[0].args[0][-2:], ["origin", "refs/heads/main"])
        self.assertEqual(git.call_args_list[1].args[0], ["show", "FETCH_HEAD:pinas_epg001.xml"])

    def test_transient_fetch_retries_without_using_candidate(self):
        git = Mock(side_effect=[subprocess.CalledProcessError(1, "git"), b"", b"published"])
        pause = Mock()
        self.assertEqual(published_reference("failure", git=git, pause=pause)[0], b"published")
        pause.assert_called_once_with(5)

    def test_github_unreachable_fails_verification(self):
        git = Mock(side_effect=subprocess.CalledProcessError(1, "git"))
        local = Mock(return_value=b"unpublished")
        with self.assertRaises(subprocess.CalledProcessError):
            published_reference("failure", git=git, read_local=local, pause=lambda _: None)
        self.assertEqual(git.call_count, 3)
        local.assert_not_called()
