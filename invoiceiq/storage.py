"""Blob storage behind a tiny interface; blobs are Fernet-encrypted at rest in both backends."""

import os
from pathlib import Path
from typing import Protocol

from cryptography.fernet import Fernet

from .config import Settings


class Storage(Protocol):
    def put(self, key: str, data: bytes) -> None: ...
    def get(self, key: str) -> bytes: ...
    def delete(self, key: str) -> None: ...


def load_cipher(s: Settings) -> Fernet:
    if s.encryption_key:
        return Fernet(s.encryption_key.encode())
    path = Path(s.data_dir) / ".fernet"
    path.parent.mkdir(parents=True, exist_ok=True)
    try:  # O_EXCL: concurrent processes agree on a single key
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(Fernet.generate_key())
    except FileExistsError:
        pass
    return Fernet(path.read_bytes().strip())


class LocalStorage:
    def __init__(self, root: str, cipher: Fernet):
        self.root, self.cipher = Path(root), cipher
        self.root.mkdir(parents=True, exist_ok=True)

    def put(self, key: str, data: bytes) -> None:
        p = self.root / key
        tmp = p.with_suffix(".tmp")
        tmp.write_bytes(self.cipher.encrypt(data))
        tmp.replace(p)  # atomic

    def get(self, key: str) -> bytes:
        return self.cipher.decrypt((self.root / key).read_bytes())

    def delete(self, key: str) -> None:
        (self.root / key).unlink(missing_ok=True)


class S3Storage:
    def __init__(self, s: Settings, cipher: Fernet):
        import boto3
        from botocore.exceptions import ClientError

        self.cipher, self.bucket = cipher, s.s3_bucket
        self.client = boto3.client(
            "s3",
            endpoint_url=s.s3_endpoint,
            aws_access_key_id=s.s3_access_key,
            aws_secret_access_key=s.s3_secret_key,
            region_name="us-east-1",
        )
        try:
            self.client.head_bucket(Bucket=self.bucket)
        except ClientError:
            try:
                self.client.create_bucket(Bucket=self.bucket)
            except ClientError as e:  # another process created it first
                if e.response["Error"]["Code"] not in ("BucketAlreadyOwnedByYou", "BucketAlreadyExists"):
                    raise

    def put(self, key: str, data: bytes) -> None:
        self.client.put_object(Bucket=self.bucket, Key=key, Body=self.cipher.encrypt(data))

    def get(self, key: str) -> bytes:
        body = self.client.get_object(Bucket=self.bucket, Key=key)["Body"].read()
        return self.cipher.decrypt(body)

    def delete(self, key: str) -> None:
        self.client.delete_object(Bucket=self.bucket, Key=key)


def make_storage(s: Settings) -> Storage:
    cipher = load_cipher(s)
    if s.storage_backend == "s3":
        return S3Storage(s, cipher)
    return LocalStorage(str(Path(s.data_dir) / "blobs"), cipher)
