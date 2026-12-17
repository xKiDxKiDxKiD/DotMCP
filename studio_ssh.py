"""Transfer immutable files in ~/.dotmcp/studio-transfer over an OpenSSH alias.

Install this helper as .dotmcp/studio-transfer/studio_ssh.py in the Ubuntu SSH
account's home. On the client, use `python studio_ssh.py push ALIAS FILE_ID`
or `python studio_ssh.py pull ALIAS FILE_ID`. Put the source in its host's
spool under FILE_ID before starting. Both spools need hard link support.
"""

import argparse
import hashlib
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
from contextlib import contextmanager


SPOOL = Path(".dotmcp") / "studio-transfer"
HELPER = (SPOOL / "studio_ssh.py").as_posix()
BLOCK = 1024 * 1024
FILE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,119}")
SSH_ALIAS = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
METADATA = re.compile(rb"([0-9]{1,19}) ([0-9a-f]{64})\n")
WINDOWS_DEVICE = re.compile(r"(?:con|prn|aux|nul|com[0-9]|lpt[0-9])", re.I)


class TransferError(Exception):
    pass


def validate_file_id(value):
    if (not FILE_ID.fullmatch(value) or value.endswith(".")
            or WINDOWS_DEVICE.fullmatch(value.split(".")[0])
            or value.casefold() == "studio_ssh.py"):
        raise TransferError("Invalid file ID")
    return value


def plain_path(path, kind):
    info = path.lstat()
    if (not kind(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise TransferError(f"Unexpected file type: {path.name}")
    return info


def spool_path():
    spool = Path.home() / SPOOL
    for directory in (spool.parent, spool):
        directory.mkdir(mode=0o700, exist_ok=True)
        plain_path(directory, stat.S_ISDIR)
    return spool


@contextmanager
def open_regular(path, mode, *, create=False, single_link=False):
    flags = os.O_RDONLY if mode == "rb" else os.O_RDWR
    flags |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    if create:
        try:
            fd = os.open(path, flags | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            plain_path(path, stat.S_ISREG)
            fd = os.open(path, flags)
    else:
        plain_path(path, stat.S_ISREG)
        fd = os.open(path, flags)
    with os.fdopen(fd, mode) as file:
        info = os.fstat(file.fileno())
        if (not os.path.samestat(info, plain_path(path, stat.S_ISREG))
                or (single_link and info.st_nlink != 1)):
            raise TransferError(f"Unexpected file identity: {path.name}")
        yield file


@contextmanager
def destination_lock(spool, file_id):
    key = file_id.casefold()
    with open_regular(spool / f".{key}.lock", "r+b", create=True, single_link=True) as lock:
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise TransferError("Another transfer is using this file ID") from error
        yield


def copy_exact(source, size, *, sink=None, digest=None):
    while size:
        chunk = source.read(min(BLOCK, size))
        if not chunk:
            raise TransferError("Transfer ended early")
        size -= len(chunk)
        if sink is not None:
            sink.write(chunk)
        if digest is not None:
            digest.update(chunk)


def send_line(destination, line):
    destination.write(line + b"\n")
    destination.flush()


def read_metadata(line):
    match = METADATA.fullmatch(line)
    if match is None:
        raise TransferError("Invalid transfer metadata")
    return int(match[1]), match[2].decode("ascii")


def send_file(spool, file_id, incoming, outgoing):
    with open_regular(spool / validate_file_id(file_id), "rb") as source:
        size = os.fstat(source.fileno()).st_size
        digest = hashlib.sha256()
        copy_exact(source, size, digest=digest)
        send_line(outgoing, f"{size} {digest.hexdigest()}".encode("ascii"))
        reply = incoming.readline(96)
        if reply == b"done\n":
            return
        offset, prefix = read_metadata(reply)
        if offset > size:
            raise TransferError("Resume offset exceeds source size")
        source.seek(0)
        digest = hashlib.sha256()
        copy_exact(source, offset, digest=digest)
        if digest.hexdigest() != prefix:
            raise TransferError("Resume data does not match the source")
        copy_exact(source, size - offset, sink=outgoing)
        outgoing.flush()
        if incoming.readline(96) != b"done\n":
            raise TransferError("Destination did not verify the file")


def receive_file(spool, file_id, incoming, outgoing):
    final = spool / validate_file_id(file_id)
    size, expected = read_metadata(incoming.readline(96))
    stage = spool / f".{file_id}.{expected}.part"
    with destination_lock(spool, file_id):
        try:
            with open_regular(final, "rb") as existing:
                digest = hashlib.sha256()
                if os.fstat(existing.fileno()).st_size != size:
                    raise TransferError("File ID already exists with different content")
                copy_exact(existing, size, digest=digest)
                if digest.hexdigest() != expected:
                    raise TransferError("File ID already exists with different content")
        except FileNotFoundError:
            with open_regular(stage, "r+b", create=True, single_link=True) as partial:
                offset = os.fstat(partial.fileno()).st_size
                if offset > size:
                    raise TransferError("Partial file exceeds source size")
                digest = hashlib.sha256()
                copy_exact(partial, offset, digest=digest)
                send_line(outgoing, f"{offset} {digest.hexdigest()}".encode("ascii"))
                copy_exact(incoming, size - offset, sink=partial, digest=digest)
                if digest.hexdigest() != expected:
                    raise TransferError("SHA-256 verification failed")
                partial.flush()
                os.fsync(partial.fileno())
            os.link(stage, final)
            stage.unlink()
        send_line(outgoing, b"done")


def ssh_command(mode, alias, file_id):
    if not SSH_ALIAS.fullmatch(alias):
        raise TransferError("Invalid SSH alias")
    destination = "_receive" if mode == "push" else "_send"
    return [
        "ssh", "-T", "-oBatchMode=yes", "-oStrictHostKeyChecking=yes",
        "-oUpdateHostKeys=no", "-oForwardAgent=no", "-oClearAllForwardings=yes",
        "-oPermitLocalCommand=no", "-oConnectTimeout=15", "-oServerAliveInterval=15",
        "-oServerAliveCountMax=3", "--", alias, "python3", HELPER, destination,
        validate_file_id(file_id),
    ]


def transfer(mode, alias, file_id):
    command = ssh_command(mode, alias, file_id)
    spool = spool_path()
    action = send_file if mode == "push" else receive_file
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as process:
        try:
            action(spool, file_id, process.stdout, process.stdin)
            process.stdin.close()
            if process.wait():
                raise TransferError("SSH helper failed")
        except BaseException:
            process.terminate()
            raise


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    for mode in ("push", "pull", "_send", "_receive"):
        sub = modes.add_parser(mode)
        if not mode.startswith("_"):
            sub.add_argument("alias")
        sub.add_argument("file_id")
    args = parser.parse_args(argv)
    try:
        if args.mode == "_send":
            send_file(spool_path(), args.file_id, sys.stdin.buffer, sys.stdout.buffer)
        elif args.mode == "_receive":
            receive_file(spool_path(), args.file_id, sys.stdin.buffer, sys.stdout.buffer)
        else:
            transfer(args.mode, args.alias, args.file_id)
    except (OSError, TransferError) as error:
        print(f"studio-ssh: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
