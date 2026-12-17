import hashlib
import io
import os
from pathlib import Path
import socket
import stat
from concurrent.futures import ThreadPoolExecutor
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import studio_ssh as transfer


class StudioSSHTests(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(TemporaryDirectory())
        self.source = Path(temp) / "source"
        self.target = Path(temp) / "target"
        self.source.mkdir()
        self.target.mkdir()
        self.file_id = "sample.dat"
        self.payload = b"a\x00b\r\n" * (transfer.BLOCK // 4)
        self.sha = hashlib.sha256(self.payload).hexdigest()
        self.header = f"{len(self.payload)} {self.sha}\n".encode()
        self.partial = self.target / f".{self.file_id}.{self.sha}.part"
        self.in_file = self.source / self.file_id
        self.out_file = self.target / self.file_id
        self.in_file.write_bytes(self.payload)

    def exchange(self, source, target):
        def endpoint(action, directory, channel):
            with channel, channel.makefile("rb") as received, channel.makefile("wb") as sent:
                action(directory, self.file_id, received, sent)

        a, b = socket.socketpair()
        a.settimeout(5)
        b.settimeout(5)
        with ThreadPoolExecutor(2) as pool:
            sender = pool.submit(endpoint, transfer.send_file, source, a)
            receiver = pool.submit(endpoint, transfer.receive_file, target, b)
            receiver.result()
            sender.result()

    def test_interruption_then_bidirectional_resume_and_retry(self):
        prefix = self.payload[:12345]
        with self.assertRaisesRegex(transfer.TransferError, "ended early"):
            transfer.receive_file(self.target, self.file_id, io.BytesIO(self.header + prefix), io.BytesIO())
        self.assertEqual(self.partial.read_bytes(), prefix)
        self.assertFalse(self.out_file.exists())

        self.exchange(self.source, self.target)
        self.assertEqual(self.out_file.read_bytes(), self.payload)
        self.assertFalse(self.partial.exists())
        original = self.out_file.stat()
        self.exchange(self.source, self.target)
        self.assertEqual(self.out_file.stat().st_mtime_ns, original.st_mtime_ns)

        self.in_file.unlink()
        self.exchange(self.target, self.source)
        self.assertEqual(self.in_file.read_bytes(), self.payload)

    def test_bad_sha_and_existing_destination(self):
        corrupted = b"z" + self.payload[1:]
        with self.assertRaisesRegex(transfer.TransferError, "SHA-256"):
            transfer.receive_file(self.target, self.file_id, io.BytesIO(self.header + corrupted), io.BytesIO())
        self.assertFalse(self.out_file.exists())
        self.out_file.write_bytes(corrupted)
        with self.assertRaisesRegex(transfer.TransferError, "already exists"):
            transfer.receive_file(self.target, self.file_id, io.BytesIO(self.header), io.BytesIO())
        self.assertEqual(self.out_file.read_bytes(), corrupted)

    def test_sender_requires_matching_resume_prefix(self):
        bad_prefix = b"3 " + b"0" * 64 + b"\n"
        sent = io.BytesIO()
        with self.assertRaisesRegex(transfer.TransferError, "Resume data does not match"):
            transfer.send_file(self.source, self.file_id, io.BytesIO(bad_prefix), sent)
        self.assertEqual(sent.getvalue(), self.header)

    def test_spool_fails_closed_on_links(self):
        try:
            self.out_file.symlink_to(self.in_file)
        except OSError as error:
            self.skipTest(f"System prevented symlink creation: {error}")
        with self.assertRaisesRegex(transfer.TransferError, "Unexpected file type"):
            transfer.receive_file(self.target, self.file_id, io.BytesIO(self.header), io.BytesIO())
        with self.assertRaisesRegex(transfer.TransferError, "Unexpected file type"):
            transfer.send_file(self.target, self.file_id, io.BytesIO(), io.BytesIO())
        self.assertEqual(self.in_file.read_bytes(), self.payload)

    def test_spool_rejects_reparse_points_and_linked_partials(self):
        original_stat = self.in_file.lstat()
        point = type("ReparsePoint", (), {
            "st_mode": original_stat.st_mode,
            "st_file_attributes": stat.FILE_ATTRIBUTE_REPARSE_POINT,
        })()
        with patch.object(Path, "lstat", return_value=point):
            with self.assertRaisesRegex(transfer.TransferError, "Unexpected file type"):
                transfer.plain_path(self.in_file, stat.S_ISREG)
        os.link(self.in_file, self.partial)
        with self.assertRaisesRegex(transfer.TransferError, "Unexpected file identity"):
            transfer.receive_file(self.target, self.file_id, io.BytesIO(self.header), io.BytesIO())
        self.assertEqual(self.in_file.read_bytes(), self.payload)

    def test_publish_cannot_replace_file_created_after_verification(self):
        link = os.link

        def conflicting_link(stage, final):
            final.write_bytes(b"concurrent file")
            link(stage, final)

        with patch.object(transfer.os, "link", side_effect=conflicting_link):
            with self.assertRaises(FileExistsError):
                transfer.receive_file(self.target, self.file_id, io.BytesIO(self.header + self.payload), io.BytesIO())
        self.assertEqual(self.out_file.read_bytes(), b"concurrent file")
        self.assertEqual(self.partial.read_bytes(), self.payload)

    def test_cli_uses_fixed_helper_and_strict_host_checking(self):
        push = transfer.ssh_command("push", "my-alias", self.file_id)
        self.assertIn("-oStrictHostKeyChecking=yes", push)
        self.assertIn("-oBatchMode=yes", push)
        self.assertEqual(push[-6:], ["--", "my-alias", "python3", transfer.HELPER, "_receive", self.file_id])
        self.assertEqual(transfer.ssh_command("pull", "my-alias", self.file_id)[-2], "_send")
        for alias in ("-oProxyCommand=id", "user@host", "host;whoami"):
            with self.subTest(alias=alias), self.assertRaises(transfer.TransferError):
                transfer.ssh_command("push", alias, self.file_id)
        for file_id in ("../sample", "C:sample", "sample/other", "CON.bin", "studio_ssh.py", "bad id"):
            with self.subTest(file_id=file_id), self.assertRaises(transfer.TransferError):
                transfer.validate_file_id(file_id)
        with patch.object(transfer.Path, "home", return_value=self.target):
            self.assertEqual(transfer.spool_path(), self.target / ".dotmcp" / "studio-transfer")


if __name__ == "__main__":
    unittest.main()
