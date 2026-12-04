import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from scripts.pipeline.host import (  # noqa: E402
    HostMismatch,
    build_info_commit,
    file_sha256,
    host_digests,
    resolve_host,
)

SHA = "588e2fde86f306373653d8ce48bb335738831c80"


def fake_nightly(root: Path) -> Path:
    (root / "bin").mkdir(parents=True)
    (root / "libexec").mkdir()
    (root / "rt").mkdir()
    (root / "lib" / "std").mkdir(parents=True)
    launcher = root / "bin" / "aura"
    launcher.write_text('#!/bin/sh\nexec "$d/rt/ld.so" "$d/libexec/aura" "$@"\n')
    (root / "libexec" / "aura").write_bytes(b"\x7fELF real binary")
    (root / "rt" / "ld.so").write_bytes(b"loader")
    (root / "BUILD-INFO").write_text(f"aura nightly linux-x86_64\ncommit {SHA}\n")
    return launcher


class NightlyPin(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.bin = fake_nightly(Path(self.tmp.name) / "n")
        self.dg = host_digests(self.bin)

    def tearDown(self):
        self.tmp.cleanup()

    def pin(self, **kw):
        p = {"aura_sha": SHA, "bin_sha256": [self.dg["bin_sha256"]],
             "launcher_sha256": [self.dg["launcher_sha256"]], "rt_tree_sha256": [self.dg["rt_tree_sha256"]]}
        p.update(kw)
        return p

    def test_digest_is_the_real_binary(self):
        self.assertEqual(self.dg["bin_sha256"], file_sha256(self.bin.parent.parent / "libexec" / "aura"))
        self.assertEqual(self.dg["launcher_sha256"], file_sha256(self.bin))
        self.assertEqual(build_info_commit(self.bin), SHA)

    def test_resolves(self):
        h = resolve_host(aura_bin=str(self.bin), pin=self.pin())
        self.assertEqual(h.src_sha, SHA)
        self.assertEqual(h.lib, self.bin.parent.parent / "lib")
        self.assertEqual(h.as_manifest()["launcher_sha256"], self.dg["launcher_sha256"])

    def test_launcher_sha_alone_is_not_enough(self):
        with self.assertRaises(HostMismatch):
            resolve_host(aura_bin=str(self.bin), pin=self.pin(bin_sha256=[self.dg["launcher_sha256"]]))

    def test_swapped_rt_is_refused(self):
        (self.bin.parent.parent / "rt" / "ld.so").write_bytes(b"other loader")
        with self.assertRaises(HostMismatch):
            resolve_host(aura_bin=str(self.bin), pin=self.pin())

    def test_other_commit_is_refused(self):
        with self.assertRaises(HostMismatch):
            resolve_host(aura_bin=str(self.bin), pin=self.pin(aura_sha="133d701688aeb18044fa2e46410b3dbb0cb012e6"))

    def test_plain_binary_unchanged(self):
        plain = Path(self.tmp.name) / "plain" / "build" / "aura"
        plain.parent.mkdir(parents=True)
        plain.write_bytes(b"\x7fELF plain")
        self.assertEqual(host_digests(plain), {"bin_sha256": file_sha256(plain)})


if __name__ == "__main__":
    unittest.main()
