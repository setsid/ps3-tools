from . import aes

CI_HASH_AT = 0x60

CONTENT_ID_AT = 0x10
CONTENT_ID_BYTES = 0x30
CID_FN_HASH_AT = 0x50


def cid_fn_hash(store, content_id, filename):
    if len(content_id) != CONTENT_ID_BYTES:
        raise ValueError(f"the content ID field is {CONTENT_ID_BYTES} bytes, "
                         f"got {len(content_id)}")
    name = filename.encode() if isinstance(filename, str) else bytes(filename)
    return aes.omac1(store.named_key("NP_tid"), bytes(content_id) + name)


def ci_hash(store, block, klicensee):
    klic = bytes(klicensee)
    if len(klic) != 16:
        raise ValueError(f"a klicensee is sixteen bytes, got {len(klic)}")
    key = aes.xor_bytes(store.named_key("NP_ci"), klic)
    return aes.omac1(key, bytes(block)[:CI_HASH_AT])
