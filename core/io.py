"""파이프라인 공통 파일 입출력. 표준 라이브러리만 쓴다."""
from __future__ import annotations

import json
from pathlib import Path


def read_json(path) -> dict:
    with open(path, encoding="utf-8") as fp:
        return json.load(fp)


def write_json(path, obj) -> None:
    """폴더를 만들고 임시 파일에 쓴 뒤 바꿔 끼운다(중간에 죽어도 기존 파일이 깨지지 않게)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as fp:
        json.dump(obj, fp, ensure_ascii=False, separators=(",", ":"))
    tmp.replace(path)


def write_text(path, text: str) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8", newline="\n") as fp:
        fp.write(text)
    tmp.replace(path)
