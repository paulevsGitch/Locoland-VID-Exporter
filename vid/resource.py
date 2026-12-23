# SPDX-License-Identifier: MIT
"""RES/VID container writer and reader for Locoland sprite resources."""
from __future__ import annotations

import hashlib
import os
import struct
import tempfile
from dataclasses import dataclass, field
from typing import Iterable

OPT_OPT_EXIST = 0x80000000


def _pad_even(data: bytes) -> bytes:
    return data if (len(data) & 1) == 0 else data + b"\x00"


@dataclass
class ResSection:
    fourcc: bytes
    subresources: list[bytes] = field(default_factory=list)
    options: int = OPT_OPT_EXIST
    packed_diff: int = 0

    def build(self, *, pad_to_even: bool = True) -> bytes:
        """Build a chunk; only non-final chunks are padded to an even boundary."""
        if len(self.fourcc) != 4:
            raise ValueError("section FOURCC must be four bytes")
        body = bytearray(struct.pack("<III", self.options, self.packed_diff, len(self.subresources)))
        for subresource in self.subresources:
            body += struct.pack("<I", len(subresource))
            body += subresource
        payload = _pad_even(bytes(body)) if pad_to_even else bytes(body)
        return self.fourcc + struct.pack("<I", len(body)) + payload


@dataclass
class ResFile:
    resource_type: bytes = b"VID "
    sections: list[ResSection] = field(default_factory=list)

    def add_section(self, fourcc: bytes, subresources: Iterable[bytes]) -> ResSection:
        sec = ResSection(fourcc, list(subresources))
        self.sections.append(sec)
        return sec

    def build(self) -> bytes:
        if len(self.resource_type) != 4:
            raise ValueError("resource type FOURCC must be four bytes")
        body = bytearray(self.resource_type)
        for index, section in enumerate(self.sections):
            body += section.build(pad_to_even=index < len(self.sections) - 1)
        return b"RES " + struct.pack("<I", len(body)) + bytes(body)

    def write(self, path: str) -> None:
        """Atomically write a VID using a temporary directory beside the target.

        The temporary directory is removed after the write, leaving only the
        finished resource at the selected output path.
        """
        data = self.build()
        physical = os.path.abspath(path)
        directory = os.path.dirname(physical) or "."
        os.makedirs(directory, exist_ok=True)

        try:
            with tempfile.TemporaryDirectory(prefix=".locoland_vid_", dir=directory) as temp_dir:
                temp_path = os.path.join(temp_dir, os.path.basename(physical) + ".tmp")
                try:
                    with open(temp_path, "wb") as stream:
                        stream.write(data)
                        stream.flush()
                        try:
                            os.fsync(stream.fileno())
                        except OSError:
                            pass
                except PermissionError as exc:
                    raise PermissionError(
                        f"Cannot write temporary VID data in the selected output folder: {directory}"
                    ) from exc

                if os.path.exists(physical):
                    try:
                        os.chmod(physical, 0o666)
                    except OSError:
                        pass
                try:
                    os.replace(temp_path, physical)
                except PermissionError as exc:
                    raise PermissionError(
                        f"Cannot replace the output VID because it is locked or not writable: {physical}. "
                        "Close the game/editor and check file permissions."
                    ) from exc

            expected_size = len(data)
            actual_size = os.path.getsize(physical) if os.path.exists(physical) else -1
            if actual_size != expected_size:
                raise OSError(
                    f"Output VID write verification failed: expected {expected_size} bytes, got {actual_size}"
                )
            expected_hash = hashlib.sha256(data).hexdigest()
            with open(physical, "rb") as verify_stream:
                actual_hash = hashlib.sha256(verify_stream.read()).hexdigest()
            if actual_hash != expected_hash:
                raise OSError("Output VID write verification failed: bytes differ from the encoded resource")
        except OSError:
            raise


@dataclass
class ParsedSection:
    fourcc: bytes
    size: int
    options: int
    packed_diff: int
    subresources: list[bytes]
    offset: int


@dataclass
class ParsedResFile:
    signature: bytes
    resource_type: bytes
    sections: list[ParsedSection]

    def first(self, fourcc: bytes) -> ParsedSection | None:
        for sec in self.sections:
            if sec.fourcc == fourcc:
                return sec
        return None


def parse_res_file(path: str) -> ParsedResFile:
    with open(path, "rb") as f:
        data = f.read()
    if len(data) < 12:
        raise ValueError("file is too small for RES header")
    sig = data[0:4]
    if sig not in (b"RES ", b"RIFF"):
        raise ValueError("invalid resource signature")
    declared = struct.unpack_from("<I", data, 4)[0]
    if declared + 8 > len(data):
        raise ValueError("declared RES length exceeds file size")
    rtype = data[8:12]
    sections: list[ParsedSection] = []
    pos = 12
    end = min(len(data), declared + 8)
    while pos + 8 <= end:
        four = data[pos:pos + 4]
        size = struct.unpack_from("<I", data, pos + 4)[0]
        body_pos = pos + 8
        body_end = body_pos + size
        if body_end > end:
            raise ValueError(f"section {four!r} exceeds file size")
        if size < 16:
            raise ValueError(f"section {four!r} is too small")
        options, packed_diff, sub_no = struct.unpack_from("<III", data, body_pos)
        sub_pos = body_pos + 12
        subs: list[bytes] = []
        for _ in range(sub_no):
            if sub_pos + 4 > body_end:
                raise ValueError(f"section {four!r} has truncated subresource size")
            sub_size = struct.unpack_from("<I", data, sub_pos)[0]
            sub_pos += 4
            if sub_pos + sub_size > body_end:
                raise ValueError(f"section {four!r} has truncated subresource payload")
            subs.append(data[sub_pos:sub_pos + sub_size])
            sub_pos += sub_size
        sections.append(ParsedSection(four, size, options, packed_diff, subs, pos))
        pos += 8 + ((size + 1) & ~1)
    return ParsedResFile(sig, rtype, sections)
