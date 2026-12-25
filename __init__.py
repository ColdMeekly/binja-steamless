"""Unpacks SteamStub-protected executables with Steamless while Binary Ninja opens them.

SteamStub is registered as a container transform, so detection, loading and the
``files.container.*`` settings behave exactly as they do for Zip, Gzip and friends.
The unpacking itself is done by the unmodified Steamless CLI, which is downloaded into ``bin/``
the first time it is needed.

What the packed file was is kept in the view's ``steamstub`` metadata, which is saved in
databases: ``bv.get_metadata("steamstub")``.
"""

import hashlib
import http.client
import io
import re
import struct
import subprocess
import sys
import tempfile
import threading
import urllib.request
import zipfile
from pathlib import Path

from binaryninja import BinaryViewType, DataBuffer, Logger, Transform
from binaryninja.enums import MetadataStoreFlag, TransformCapabilities, TransformResult, TransformType

CLI = Path(__file__).resolve().parent / "bin" / "Steamless.CLI.exe"
RELEASE_URL = "https://github.com/atom0s/Steamless/releases/download/v3.1.0.5/Steamless.v3.1.0.5.-.by.atom0s.zip"
RELEASE_SHA256 = "e3e2d22e098ff3fb359b2876aa2bed9596f0501e6ff588cbffae90a76d2dc4f5"
DOWNLOAD_TIMEOUT_SECONDS = 30
# Without these Steamless zeroes the Rich header and the PE checksum.
CLI_OPTIONS = ("--keepstub", "--recalcchecksum")
TIMEOUT_SECONDS = 300
METADATA_KEY = "steamstub"

# Stub prologues of every variant Steamless supports. Matching these as well as the section
# name keeps unrelated files that happen to have a .bind section on the normal loading path.
STUB = re.compile(
	rb"\x60\x81\xEC\x00\x10\x00\x00\xBE....\xB9\x6A"  # 1.0 x86
	rb"|\x53\x51\x52\x56\x57\x55\x8B\xEC\x81\xEC\x00\x10\x00\x00[\xBE\xC7]"  # 2.0, 2.1 x86
	rb"|\xE8\x00\x00\x00\x00\x50\x53\x51\x52\x56\x57\x55",  # 3.x x86, x64
	re.DOTALL,
)

log = Logger(0, "Steamless")
install_lock = threading.Lock()


class UnpackError(Exception):
	pass


def parse_pe(read):
	"""Return (entry point RVA, [(name, virtual size, RVA, raw size, raw offset)]), or None if not a PE."""
	dos = read(0, 0x40)
	if len(dos) < 0x40 or dos[:2] != b"MZ":
		return None
	pe = struct.unpack_from("<I", dos, 0x3C)[0]
	header = read(pe, 44)
	if len(header) < 44 or header[:4] != b"PE\0\0":
		return None
	section_count = struct.unpack_from("<H", header, 6)[0]
	optional_size = struct.unpack_from("<H", header, 20)[0]
	entry_point = struct.unpack_from("<I", header, 40)[0]
	table = read(pe + 24 + optional_size, section_count * 40)
	sections = [struct.unpack_from("<8sIIII", table, offset) for offset in range(0, len(table) - 39, 40)]
	return entry_point, sections


def read_bind_section(view) -> bytes:
	"""Return the raw contents of the PE's .bind section, or b"" if there is none."""
	pe = parse_pe(view.read)
	if pe is not None:
		for name, _, _, raw_size, raw_offset in pe[1]:
			if name == b".bind\0\0\0":
				return view.read(raw_offset, raw_size)
	return b""


def read_header_31_x64(data: bytes) -> dict:
	"""Decode the App ID and DRM flags from the 3.1 x64 stub header that precedes the entry point."""
	entry_point, sections = parse_pe(lambda offset, size: data[offset:offset + size])
	for _, virtual_size, rva, raw_size, raw_offset in sections:
		if rva <= entry_point < rva + max(virtual_size, raw_size):
			end = raw_offset + entry_point - rva
			break
	else:
		return {}
	if end < 0xF0 or end > len(data):
		return {}
	encoded = struct.unpack_from("<60I", data, end - 0xF0)
	# Each dword is XORed with the encoded dword before it.
	header = [value ^ key for key, value in zip(encoded, encoded[1:])]
	if header[0] != 0xC0DEC0DF:
		return {}  # The stub runs from a TLS callback instead, so its header is elsewhere.
	return {"app_id": header[13], "drm_flags": header[14]}


def describe(packed: bytes, unpacked: bytes, variant: str) -> dict:
	info = {
		"variant": variant,
		"packed_sha256": hashlib.sha256(packed).hexdigest(),
		"packed_entry_rva": parse_pe(lambda offset, size: packed[offset:offset + size])[0],
		"original_entry_rva": parse_pe(lambda offset, size: unpacked[offset:offset + size])[0],
	}
	if variant == "3.1 (x64)":
		info.update(read_header_31_x64(packed))
	return info


def install_steamless():
	"""Download the pinned Steamless release into bin/ unless it is already there."""
	with install_lock:
		if CLI.is_file():
			return
		log.log_info(f"Downloading {RELEASE_URL}")
		try:
			with urllib.request.urlopen(RELEASE_URL, timeout=DOWNLOAD_TIMEOUT_SECONDS) as response:
				archive = response.read()
		except (OSError, http.client.HTTPException) as error:
			raise UnpackError(
				f"could not download Steamless: {error}\nTo install it by hand, extract {RELEASE_URL} into {CLI.parent}"
			) from error
		digest = hashlib.sha256(archive).hexdigest()
		if digest != RELEASE_SHA256:
			raise UnpackError(f"the Steamless download has SHA-256 {digest}, expected {RELEASE_SHA256}; not using it")
		with zipfile.ZipFile(io.BytesIO(archive)) as release:
			# The CLI goes last because its presence marks the installation as complete.
			for name in sorted(release.namelist(), key=lambda name: name == CLI.name):
				release.extract(name, CLI.parent)


def unpack(data: bytes) -> tuple[bytes, str]:
	"""Return the unpacked file and the SteamStub variant, e.g. "3.1 (x64)"."""
	install_steamless()

	# Steamless writes its output beside its input, so work on a copy. Antivirus scanners can
	# briefly hold the files open, which must not turn a finished unpack into a failure.
	with tempfile.TemporaryDirectory(prefix="binja_steamless_", ignore_cleanup_errors=True) as directory:
		packed = Path(directory, "packed.exe")
		packed.write_bytes(data)
		try:
			result = subprocess.run(
				[str(CLI), *CLI_OPTIONS, str(packed)],
				stdin=subprocess.DEVNULL,
				stdout=subprocess.PIPE,
				stderr=subprocess.STDOUT,
				timeout=TIMEOUT_SECONDS,
				creationflags=subprocess.CREATE_NO_WINDOW,
			)
		except subprocess.TimeoutExpired as error:
			raise UnpackError(f"Steamless did not finish within {TIMEOUT_SECONDS} seconds") from error

		output = result.stdout.decode("utf-8", "replace")
		if result.returncode != 0:
			raise UnpackError(f"Steamless could not unpack this file:\n{output[output.find('['):].strip()}")

		variant = "unknown"
		for line in output.splitlines():
			if line.startswith("[Steamless.Unpacker."):
				message = line.partition("] ")[2]
				match = re.match(r"File is packed with SteamStub Variant (.+)!", message)
				if match:
					variant = match[1]
					log.log_info(message)
				else:
					log.log_debug(message)
		return Path(directory, "packed.exe.unpacked.exe").read_bytes(), variant


class SteamStub(Transform):
	transform_type = TransformType.DecodeTransform
	capabilities = TransformCapabilities.TransformSupportsDetection | TransformCapabilities.TransformSupportsContext
	name = "SteamStub"
	long_name = "SteamStub (Steamless)"
	group = "Container"

	def can_decode(self, input):
		return STUB.search(read_bind_section(input)) is not None

	def perform_decode(self, data, params):
		try:
			return unpack(data)[0]
		except (UnpackError, OSError) as error:
			log.log_error(str(error))
			return None

	def perform_decode_with_context(self, context, params):
		name = Path(context.filename).name
		packed = context.input.read(0, context.input.length)
		try:
			data, variant = unpack(packed)
		except (UnpackError, OSError) as error:
			log.log_error(f"{name}: {error}")
			context.transform_result = TransformResult.TransformFailure
			return False
		context.create_child(DataBuffer(data), name)
		context.metadata_obj[METADATA_KEY] = describe(packed, data, variant)
		return True


def store_provenance(view):
	"""Copy the details from the container chain, which databases drop, into saved metadata."""
	if view.parent_view is None:
		return
	container = view.parent_view.auto_metadata.get("container", {})
	for stage in container.get("chain", []):
		if METADATA_KEY in stage:
			view.store_metadata(METADATA_KEY, stage[METADATA_KEY], MetadataStoreFlag.MetadataStorePersistent)


if sys.platform == "win32":
	SteamStub.register()
	BinaryViewType.add_binaryview_finalized_event(store_provenance)
else:
	log.log_warn("Steamless needs the .NET Framework, so SteamStub unpacking is only available on Windows")
