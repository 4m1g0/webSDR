"""AES / CMAC / CTR against published vectors (FIPS-197, RFC 4493, NIST SP 800-38A)."""
import pytest

from websdr.apps.lora import crypto

H = bytes.fromhex


@pytest.mark.parametrize("key,ct", [
    ("000102030405060708090a0b0c0d0e0f", "69c4e0d86a7b0430d8cdb78070b4c55a"),
    ("000102030405060708090a0b0c0d0e0f1011121314151617", "dda97ca4864cdfe06eaf70a0ec0d7191"),
    ("000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f", "8ea2b7ca516745bfeafc49904b496089"),
])
def test_fips197_appendix_c(key, ct):
    pt = H("00112233445566778899aabbccddeeff")
    a = crypto.AES(H(key))
    assert a.encrypt_block(pt) == H(ct)
    assert a.decrypt_block(H(ct)) == pt


def test_fips197_appendix_b_and_sbox():
    assert crypto.aes_encrypt(H("2b7e151628aed2a6abf7158809cf4f3c"), H("3243f6a8885a308d313198a2e0370734")) == \
        H("3925841d02dc09fbdc118597196a0b32")
    assert crypto.SBOX[0x00] == 0x63 and crypto.SBOX[0x53] == 0xED and crypto.SBOX[0xFF] == 0x16


M = H("6bc1bee22e409f96e93d7e117393172aae2d8a571e03ac9c9eb76fac45af8e5130c81c46a35ce411e5fbc1191a0a52eff69f2445df4f9b17ad2b417be66c3710")


@pytest.mark.parametrize("n,tag", [(0, "bb1d6929e95937287fa37d129b756746"), (16, "070a16b46b4d4144f79bdd9dd04a287c"),
                                   (40, "dfa66747de9ae63030ca32611497c827"), (64, "51f0bebf7e3b9d92fc49741779363cfe")])
def test_rfc4493_cmac(n, tag):
    assert crypto.aes_cmac(H("2b7e151628aed2a6abf7158809cf4f3c"), M[:n]) == H(tag)


def test_sp800_38a_ctr_and_roundtrip():
    key, ctr = H("2b7e151628aed2a6abf7158809cf4f3c"), H("f0f1f2f3f4f5f6f7f8f9fafbfcfdfeff")
    ct = crypto.aes_ctr(key, ctr, M[:32])
    assert ct == H("874d6191b620e3261bef6864990db6ce9806f66b7970fdff8617187bb9fffdff")
    assert crypto.aes_ctr(key, ctr, ct) == M[:32]
    assert crypto.aes_ctr(key, ctr, M[:5]) == ct[:5]
