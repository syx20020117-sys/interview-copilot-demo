"""One opt-in self voiceprint per data directory, encrypted for the Windows user."""
from __future__ import annotations

import json
import math
from pathlib import Path
from tempfile import NamedTemporaryFile

from . import speakers, storage


_FILE = "voiceprint.dpapi"
_MAX_BYTES = 128 * 1024


def _validated(vector):
    if (not isinstance(vector, list) or not 2 <= len(vector) <= 4096
            or not all(type(x) in (int, float) and math.isfinite(x) for x in vector)
            or not math.isclose(math.hypot(*vector), 1.0, abs_tol=1e-4)):
        raise ValueError("声纹特征无效。")
    return vector


def exists(root: Path) -> bool:
    return (root / _FILE).is_file()


def save(root: Path, vector: list[float]) -> None:
    """Encrypt before creating even the temporary file. Preserve the old record on failure."""
    try:
        record = {"model": speakers.MODEL_SHA256, "vector": _validated(vector)}
        encrypted = storage._dpapi(json.dumps(record, allow_nan=False).encode("utf-8"))
        if not encrypted or len(encrypted) > _MAX_BYTES:
            raise ValueError
        temp = None
        try:
            with NamedTemporaryFile(dir=root, prefix=_FILE, delete=False) as stream:
                temp = Path(stream.name)
                stream.write(encrypted)
            temp.replace(root / _FILE)
        finally:
            if temp is not None:
                temp.unlink(missing_ok=True)
    except Exception:
        raise ValueError("无法加密保存个人声纹，请检查 Windows 账户和数据目录权限。") from None


def load(root: Path) -> list[float] | None:
    try:
        with (root / _FILE).open("rb") as stream:
            encrypted = stream.read(_MAX_BYTES + 1)
    except FileNotFoundError:
        return None
    except OSError:
        raise ValueError("无法读取个人声纹，请检查数据目录权限。") from None
    try:
        if not encrypted or len(encrypted) > _MAX_BYTES:
            raise ValueError
        record = json.loads(storage._dpapi(encrypted, decrypt=True))
        if record["model"] != speakers.MODEL_SHA256:
            raise ValueError
        return _validated(record["vector"])
    except Exception:
        raise ValueError("无法使用已保存的个人声纹，请使用原 Windows 账户或重新录制。") from None


def delete(root: Path) -> None:
    try:
        (root / _FILE).unlink(missing_ok=True)
    except OSError:
        raise ValueError("无法删除个人声纹，请检查数据目录权限。") from None
