"""💾 안전한 기록 저장 — 자동매매·학습·그림자 매매 기록을 메모리에 들고 쓰고, 디스크에는 안전하게.

- 읽기: 한 번 읽으면 메모리에 보관. 파일이 바뀌었을 때만(수정 시각) 다시 읽음 → 10초마다 여러 번 읽던 부담 제거
- 쓰기: 임시 파일에 다 쓴 뒤 바꿔치기(os.replace) → 쓰는 도중 PC 가 꺼져도 원래 파일은 안 깨짐
- 백업: 10분마다 .bak 한 벌 + 하루 한 번 _cache/backup/ 에 날짜별(14일 보관)
- 파일이 깨져 있으면 .bak → 날짜별 백업 순서로 자동 복구 (recovered() 로 알림)
"""

from __future__ import annotations

import json
import os
import shutil
import threading
import time
from datetime import datetime
from pathlib import Path

_lock = threading.RLock()
_cache: dict[str, dict] = {}
_recovered: list[str] = []
BAK_EVERY = 600


def _backup_dir(path: Path) -> Path:
    return path.parent / "backup"


def _read(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def _from_backups(path: Path):
    """깨진 파일 복구: .bak → 날짜별 백업 (최신부터)"""
    cands = [path.with_suffix(path.suffix + ".bak")]
    bdir = _backup_dir(path)
    if bdir.exists():
        cands += sorted(bdir.glob(f"{path.stem}_*{path.suffix}"), reverse=True)
    for c in cands:
        try:
            data = _read(c)
            _recovered.append(f"{path.name} 이 깨져 있어서 {c.name} 에서 복구했어요")
            return data
        except Exception:
            continue
    return None


STAT_TTL = 1.0   # 같은 파일을 1초 안에 또 읽으면 디스크 확인 생략 (이 앱이 쓴 건 메모리에 바로 반영되니 밖에서 바꾼 것만 최대 1초 늦게 보임)


def load(path: Path, default=dict) -> dict:
    """메모리에 있으면 그대로, 파일이 바뀌었으면 다시 읽기. 없거나 깨졌으면 백업 → 기본값"""
    path = Path(path)
    key = str(path)
    with _lock:
        e = _cache.get(key)
        now = time.monotonic()
        if e and e["data"] is not None and now - e.get("chk", -9) < STAT_TTL:   # ⚡ 방금(1초 안) 확인했으면 파일 확인 생략
            return e["data"]
        try:
            mt = path.stat().st_mtime_ns
        except FileNotFoundError:
            mt = None
        if e and e["data"] is not None and (e["mt"] == mt or e.get("writing")):   # 지금 쓰는 중이면 메모리 것이 최신
            e["chk"] = now
            return e["data"]
        data, fixed = None, False
        if mt is not None:
            try:
                data = _read(path)
            except Exception:
                data = _from_backups(path)
                fixed = data is not None
        if data is None:
            data = default()
        _cache[key] = {**(e or {}), "data": data, "mt": mt, "bak": e["bak"] if e else 0}
    if fixed:   # 복구한 내용으로 파일도 바로 고쳐 둠 (잠금 밖에서 — save 는 파일별 잠금을 씀)
        save(path, data)
    return data


_errors: list[str] = []
_err_at: dict[str, float] = {}


def write_text(path: Path, text: str) -> None:
    """안전하게 쓰기: 임시 파일 → 바꿔치기.
    윈도우에서 백신·OneDrive·검색 색인이 파일을 잠깐 잡고 있으면 바꿔치기가 '액세스 거부'로 실패해서
    → 조금씩 기다리며 다시 시도 → 그래도 안 되면 직접 덮어쓰기. 다 안 되면 OSError"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident() % 100000}.tmp")   # 쓰는 곳마다 다른 임시 파일
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        try:
            os.fsync(f.fileno())
        except OSError:
            pass
    last = None
    for wait in (0, 0.05, 0.1, 0.2, 0.3, 0.5, 0.8, 1.0):
        if wait:
            time.sleep(wait)
        try:
            os.replace(tmp, path)
            return
        except PermissionError as e:   # 다른 프로그램이 잠깐 잡고 있음
            last = e
        except OSError as e:
            last = e
            break
    try:   # 마지막 방법: 직접 덮어쓰기 (원래 내용은 .bak 에 있음)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        return
    except OSError as e:
        last = e
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
    raise last


_path_locks: dict[str, threading.Lock] = {}


def save(path: Path, data) -> None:
    """임시 파일에 쓰고 바꿔치기 + 가끔 백업. 디스크에 못 써도 예외를 안 냄(메모리엔 반영, 다음 저장 때 다시 시도)
    → 자동매매가 저장 실패로 멈추지 않게
    ⚡ 큰 파일(그림자 매매 30MB+)을 쓰는 동안에도 다른 기록 읽기·쓰기는 안 기다림:
       전체 잠금은 메모리 반영할 때만 잠깐, 디스크 쓰기는 파일별 잠금으로 (같은 파일은 부른 순서대로, 늦게 온 옛 내용은 건너뜀)"""
    path = Path(path)
    key = str(path)
    with _lock:
        e = _cache.setdefault(key, {"data": data, "mt": None, "bak": 0})
        e["data"] = data
        e["seq"] = seq = e.get("seq", 0) + 1
        e["writing"] = e.get("writing", 0) + 1   # 쓰는 중엔 load() 가 디스크를 다시 읽지 않고 메모리 것을 줌
        plock = _path_locks.setdefault(key, threading.Lock())
    try:
        with plock:
            if seq < e.get("written", 0):   # 더 새 내용이 이미 써졌음
                return
            try:
                txt = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
                h = hash(txt)
                if h == e.get("h") and not e.get("dirty") and path.exists():   # ⚡ 내용이 그대로면 디스크에 다시 안 씀
                    with _lock:
                        e["written"] = seq
                    return
                write_text(path, txt)
                e["h"] = h
                mt = path.stat().st_mtime_ns
            except OSError as err:
                with _lock:
                    now = time.time()
                    if now - _err_at.get(key, 0) > 300:   # 같은 파일 알림은 5분에 한 번
                        _err_at[key] = now
                        _errors.append(f"{path.name} 저장 실패 ({type(err).__name__}) — 다른 프로그램(백신·OneDrive 등)이 잡고 있는 것 같아요. 다음 저장 때 다시 시도해요")
                    e["dirty"] = True   # 메모리에만 있음 → flush() 때 다시 씀
                return
            with _lock:
                e["written"] = seq
                e["dirty"] = False
                e["mt"] = mt
                now = time.time()
                do_bak = now - e["bak"] >= BAK_EVERY
                if do_bak:
                    e["bak"] = now
            if do_bak:   # 백업 복사도 전체 잠금 밖에서 (이 파일 쓰기만 잠깐 기다림)
                try:
                    shutil.copyfile(path, path.with_suffix(path.suffix + ".bak"))
                    bdir = _backup_dir(path)
                    bdir.mkdir(exist_ok=True)
                    daily = bdir / f"{path.stem}_{datetime.now():%Y%m%d}{path.suffix}"
                    if not daily.exists():
                        shutil.copyfile(path, daily)
                        olds = sorted(bdir.glob(f"{path.stem}_*{path.suffix}"))
                        for old in olds[:-14]:
                            old.unlink(missing_ok=True)
                except OSError:
                    pass
    finally:
        with _lock:
            e["writing"] -= 1


def flush() -> list[str]:
    """앱 다시 켜기 전: 저장 실패로 메모리에만 남은 기록을 디스크에 다시 씀. 그래도 못 쓴 파일 이름 반환"""
    with _lock:   # 고를 때만 잠그고, 쓰기는 잠금 밖에서 (save 가 파일별 잠금을 씀 → 안에서 부르면 서로 기다리다 멈춤)
        todo = [(key, e["data"]) for key, e in _cache.items() if e.get("dirty") and e.get("data") is not None]
    left = []
    for key, data in todo:
        save(Path(key), data)
        if _cache[key].get("dirty"):
            left.append(Path(key).name)
    return left


def errors() -> list[str]:
    """저장 실패 알림 꺼내 가기 (한 번만)"""
    with _lock:
        out, _errors[:] = list(_errors), []
    return out


def recovered() -> list[str]:
    """복구한 일이 있으면 꺼내 가기 (한 번만)"""
    with _lock:
        out, _recovered[:] = list(_recovered), []
    return out
