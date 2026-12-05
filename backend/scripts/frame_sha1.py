"""Calculate a local file's SHA1 without contacting a remote service."""
import argparse
import hashlib
from pathlib import Path


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", type=Path)
    args = parser.parse_args()
    with args.file.open("rb") as handle:
        print(hashlib.file_digest(handle, "sha1").hexdigest())
