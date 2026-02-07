import os
import time
import hashlib
import threading
import queue
from enum import Enum
try:
    import sqlite3
except Exception:
    sqlite3 = None
import tempfile
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed

class HashCache:
    def __init__(self, db_path):
        self.db_path = db_path
        self.conn = sqlite3.connect(db_path, check_same_thread=False) if sqlite3 else None
        self.lock = threading.Lock() if sqlite3 else None
        if self.conn:
            self.conn.execute("PRAGMA journal_mode=WAL")
            try:
                self.conn.execute("PRAGMA synchronous=NORMAL")
            except Exception:
                pass
            self.conn.execute("CREATE TABLE IF NOT EXISTS cache(path TEXT PRIMARY KEY, size INTEGER, mtime REAL, md5 TEXT, sha256 TEXT, last_seen REAL)")
            self.conn.commit()
    def get(self, path, size, mtime, algo):
        if not self.conn:
            return None
        with self.lock:
            cur = self.conn.execute("SELECT md5,sha256,size,mtime FROM cache WHERE path=?", (path,))
            row = cur.fetchone()
        if not row:
            return None
        m, s, sz, mt = row
        if sz == size and abs(mt - mtime) < 1e-6:
            return m if algo == "md5" else s
        return None
    def put(self, path, size, mtime, algo, value):
        if not self.conn:
            return
        now = time.time()
        with self.lock:
            if algo == "md5":
                self.conn.execute("INSERT INTO cache(path,size,mtime,md5,last_seen) VALUES(?,?,?,?,?) ON CONFLICT(path) DO UPDATE SET size=excluded.size,mtime=excluded.mtime,md5=excluded.md5,last_seen=excluded.last_seen", (path, size, mtime, value, now))
            else:
                self.conn.execute("INSERT INTO cache(path,size,mtime,sha256,last_seen) VALUES(?,?,?,?,?) ON CONFLICT(path) DO UPDATE SET size=excluded.size,mtime=excluded.mtime,sha256=excluded.sha256,last_seen=excluded.last_seen", (path, size, mtime, value, now))
            self.conn.commit()
    def touch(self, path):
        if not self.conn:
            return
        with self.lock:
            self.conn.execute("UPDATE cache SET last_seen=? WHERE path=?", (time.time(), path))
            self.conn.commit()
    def clear(self):
        if not self.conn:
            return
        with self.lock:
            self.conn.execute("DELETE FROM cache")
            self.conn.commit()
    def close(self):
        try:
            if self.conn:
                with self.lock:
                    self.conn.close()
        except Exception:
            pass
class RecommendStrategy(Enum):
    NEWEST = "最新修改"
    LARGEST = "最大文件"
    SHORTEST_PATH = "最短路径"
    PREFER_FOLDER = "优先指定文件夹"

class Deduplicator:
    def __init__(self, progress_cb=None, cancel_event=None, use_cache=False, cache_path=None, hash_workers=None):
        self.progress_cb = progress_cb or (lambda x: None)
        self.cancel_event = cancel_event or threading.Event()
        self.pause_event = threading.Event()
        self.total_estimate = 0
        self.est_A = 0
        self.est_B = 0
        self.cache = None
        if use_cache and sqlite3 and cache_path:
            try:
                self.cache = HashCache(cache_path)
            except Exception:
                self.cache = None
        try:
            cw = os.cpu_count() or 4
            self.hash_workers = int(hash_workers) if hash_workers else max(2, min(32, cw * 2))
        except Exception:
            self.hash_workers = 8
    def _probe_access(self, path, timeout=8):
        try:
            if isinstance(path, str) and not path.startswith("\\\\"):
                return True
        except Exception:
            pass
        ok = {"v": False}
        def _do():
            try:
                if not os.path.exists(path):
                    ok["v"] = False
                    return
                if os.path.isfile(path):
                    os.stat(path)
                    ok["v"] = True
                    return
                with os.scandir(path) as it:
                    for _ in it:
                        break
                ok["v"] = True
            except Exception:
                ok["v"] = False
        t = threading.Thread(target=_do, daemon=True)
        try:
            t.start()
        except Exception:
            return False
        t.join(timeout)
        if t.is_alive():
            return False
        return bool(ok["v"])
    def pause(self):
        try:
            self.pause_event.set()
        except Exception:
            pass
    def resume(self):
        try:
            self.pause_event.clear()
        except Exception:
            pass

    def set_total_estimate(self, n):
        try:
            self.total_estimate = int(max(0, n))
        except Exception:
            self.total_estimate = 0

    def set_bucket_estimates(self, a, b):
        try:
            self.est_A = int(max(0, a))
            self.est_B = int(max(0, b))
        except Exception:
            self.est_A = 0
            self.est_B = 0

    def _progress(self, percent, status):
        percent = max(0, min(100, int(percent)))
        self.progress_cb({"type": "progress", "percent": percent, "status": status})

    def scan(self, paths, mode):
        files = []
        tag_map = {}
        if len(paths) >= 1:
            tag_map[paths[0]] = "A"
        if len(paths) >= 2:
            tag_map[paths[1]] = "B"
        inserted = 0
        total = self.total_estimate
        for p in paths:
            for root, _, names in os.walk(p):
                if self.cancel_event.is_set():
                    return []
                for n in names:
                    fp = os.path.join(root, n)
                    try:
                        st = os.stat(fp)
                        files.append({"path": fp, "size": st.st_size, "mtime": st.st_mtime, "folder": tag_map.get(p, "A")})
                        inserted += 1
                        if total > 0 and inserted % 500 == 0:
                            self._progress(min(50, int(inserted * 50 / total)), f"统计文件 {inserted}/{total}")
                    except Exception:
                        pass
        total_files = len(files)
        if total_files == 0:
            self._progress(0, "无文件")
            return []
        if total > 0:
            self._progress(min(50, int(inserted * 50 / total)), f"已收集 {inserted} 个文件")
        by_size = {}
        for fi in files:
            by_size.setdefault(fi["size"], []).append(fi)
        size_groups = [g for g in by_size.values() if len(g) > 1]
        duplicates = []
        total_candidates = sum(len(g) for g in size_groups)
        processed = 0
        for group in size_groups:
            if self.cancel_event.is_set():
                return []
            md5_map = {}
            for fi in group:
                h = self._hash_file(fi["path"], algo="md5")
                if h is None:
                    continue
                md5_map.setdefault(h, []).append(fi)
                processed += 1
                if total_candidates > 0:
                    self.progress_cb({"type": "progress", "percent": 50 + int(processed * 25 / total_candidates), "status": f"MD5 {fi['path']}", "stage": "md5", "stage_percent": int(processed * 100 / max(1, total_candidates))})
            for md5, candidates in md5_map.items():
                if len(candidates) < 2:
                    continue
                sha_map = {}
                for fi in candidates:
                    sh = self._hash_file(fi["path"], algo="sha256")
                    if sh is None:
                        continue
                    sha_map.setdefault(sh, []).append(fi)
                    processed += 1
                    if total_candidates > 0:
                        self.progress_cb({"type": "progress", "percent": 75 + int(processed * 25 / (total_candidates * 2)), "status": f"SHA256 {fi['path']}", "stage": "sha", "stage_percent": int(processed * 100 / max(1, total_candidates * 2))})
                for sh, finals in sha_map.items():
                    if len(finals) > 1:
                        grp = {"files": finals, "md5": md5, "sha256": sh}
                        duplicates.append(grp)
                        try:
                            self.progress_cb({"type": "dup_group", "group": grp})
                        except Exception:
                            pass
        self._progress(100, "完成")
        return duplicates

    def scan_mixed(self, sources):
        files = []
        insA = 0
        insB = 0
        last_push = time.time()
        for src in sources:
            while self.pause_event.is_set():
                if self.cancel_event.is_set():
                    return []
                time.sleep(0.1)
            p = src.get("path")
            folder = src.get("folder", "A")
            is_file = src.get("is_file", False)
            if not p:
                continue
            if is_file:
                try:
                    st = os.stat(p)
                    files.append({"path": p, "size": st.st_size, "mtime": st.st_mtime, "folder": folder})
                    if folder == "A":
                        insA += 1
                    else:
                        insB += 1
                    now = time.time()
                    if (insA + insB) <= 25 or (insA + insB) % 25 == 0 or (now - last_push) >= 1.0:
                        last_push = now
                        pct = min(50, int((insA + insB) * 50 / max(1, self.total_estimate)))
                        self.progress_cb({"type": "progress", "percent": pct, "status": f"统计中: {p}", "a_collected": insA, "b_collected": insB, "a_total": self.est_A, "b_total": self.est_B, "stage": "scan", "stage_percent": int((insA + insB) * 100 / max(1, self.total_estimate))})
                except Exception:
                    pass
            else:
                if not self._probe_access(p, timeout=10):
                    self.progress_cb({"type": "progress", "percent": 1, "status": f"路径不可访问或响应超时，已跳过: {p}", "a_collected": insA, "b_collected": insB, "a_total": self.est_A, "b_total": self.est_B, "stage": "scan", "stage_percent": int((insA + insB) * 100 / max(1, self.total_estimate))})
                    continue
                for root, _, names in os.walk(p):
                    if self.cancel_event.is_set():
                        return []
                    for n in names:
                        fp = os.path.join(root, n)
                        try:
                            st = os.stat(fp)
                            files.append({"path": fp, "size": st.st_size, "mtime": st.st_mtime, "folder": folder})
                            if folder == "A":
                                insA += 1
                            else:
                                insB += 1
                            now = time.time()
                            if (insA + insB) <= 25 or (insA + insB) % 25 == 0 or (now - last_push) >= 1.0:
                                last_push = now
                                pct = min(50, int((insA + insB) * 50 / max(1, self.total_estimate)))
                                self.progress_cb({"type": "progress", "percent": pct, "status": f"统计中: {fp}", "a_collected": insA, "b_collected": insB, "a_total": self.est_A, "b_total": self.est_B, "stage": "scan", "stage_percent": int((insA + insB) * 100 / max(1, self.total_estimate))})
                        except Exception:
                            pass
        total = len(files)
        if total == 0:
            self.progress_cb({"type": "progress", "percent": 0, "status": "无文件", "a_collected": insA, "b_collected": insB, "a_total": self.est_A, "b_total": self.est_B, "stage": "scan", "stage_percent": 0})
            return []
        pct = min(50, int((insA + insB) * 50 / max(1, self.total_estimate)))
        self.progress_cb({"type": "progress", "percent": pct, "status": "统计中", "a_collected": insA, "b_collected": insB, "a_total": self.est_A, "b_total": self.est_B, "stage": "scan", "stage_percent": int((insA + insB) * 100 / max(1, self.total_estimate))})
        if self.cancel_event.is_set():
            self._progress(pct, "已取消")
            return []
        by_size = {}
        for fi in files:
            by_size.setdefault(fi["size"], []).append(fi)
        size_groups = [g for g in by_size.values() if len(g) > 1]
        duplicates = []
        total_candidates = sum(len(g) for g in size_groups)
        processed = 0
        for group in size_groups:
            if self.cancel_event.is_set():
                self._progress(50, "已取消")
                return duplicates
            if self.cancel_event.is_set():
                return []
            md5_map = {}
            for fi in group:
                h = self._hash_file(fi["path"], algo="md5")
                md5_map.setdefault(h, []).append(fi)
                processed += 1
                if total_candidates > 0:
                    self.progress_cb({"type": "progress", "percent": 50 + int(processed * 25 / total_candidates), "status": f"MD5 {fi['path']}", "a_collected": insA, "b_collected": insB, "a_total": self.est_A, "b_total": self.est_B, "stage": "md5", "stage_percent": int(processed * 100 / max(1, total_candidates))})
            for md5, candidates in md5_map.items():
                if len(candidates) < 2:
                    continue
                sha_map = {}
                for fi in candidates:
                    sh = self._hash_file(fi["path"], algo="sha256")
                    sha_map.setdefault(sh, []).append(fi)
                    processed += 1
                    if total_candidates > 0:
                        self.progress_cb({"type": "progress", "percent": 75 + int(processed * 25 / (total_candidates * 2)), "status": f"SHA256 {fi['path']}", "a_collected": insA, "b_collected": insB, "a_total": self.est_A, "b_total": self.est_B, "stage": "sha", "stage_percent": int(processed * 100 / max(1, total_candidates * 2))})
                for sh, finals in sha_map.items():
                    if len(finals) > 1:
                        duplicates.append({"files": finals, "md5": md5, "sha256": sh})
        self.progress_cb({"type": "progress", "percent": 100, "status": "完成", "a_collected": insA, "b_collected": insB, "a_total": self.est_A, "b_total": self.est_B, "stage": "sha", "stage_percent": 100})
        return duplicates

    def estimate_count_stream(self, sources):
        a = 0
        b = 0
        last_push = time.time()
        for src in sources:
            p = src.get("path")
            is_file = src.get("is_file", False)
            folder = src.get("folder", "A")
            if not p:
                continue
            if is_file:
                if folder == "A":
                    a += 1
                else:
                    b += 1
                if (time.time() - last_push) >= 1.0:
                    self.est_A, self.est_B = a, b
                    self.total_estimate = a + b
                    self.progress_cb({"type": "count_update", "a_total": a, "b_total": b})
                    last_push = time.time()
            else:
                for _, _, names in os.walk(p):
                    if self.cancel_event.is_set():
                        return {"A": a, "B": b, "total": a + b}
                    n = len(names)
                    if folder == "A":
                        a += n
                    else:
                        b += n
                    if (time.time() - last_push) >= 1.0:
                        self.est_A, self.est_B = a, b
                        self.total_estimate = a + b
                        self.progress_cb({"type": "count_update", "a_total": a, "b_total": b})
                        last_push = time.time()
        self.est_A, self.est_B = a, b
        self.total_estimate = a + b
        self.progress_cb({"type": "count_update", "a_total": a, "b_total": b})
        return {"A": a, "B": b, "total": a + b}

    def estimate_count(self, sources):
        a = self.est_A
        b = self.est_B
        last_push = time.time()
        for src in sources:
            p = src.get("path")
            is_file = src.get("is_file", False)
            folder = src.get("folder", "A")
            if not p:
                continue
            if is_file:
                if folder == "A":
                    a += 1
                else:
                    b += 1
                self.est_A, self.est_B = a, b
                if (time.time() - last_push) >= 1.0:
                    self.progress_cb({"type": "count_update", "a_total": a, "b_total": b})
                    last_push = time.time()
            else:
                for _, _, names in os.walk(p):
                    if self.cancel_event.is_set():
                        return a + b
                    n = len(names)
                    if folder == "A":
                        a += n
                    else:
                        b += n
                    self.est_A, self.est_B = a, b
                    if (time.time() - last_push) >= 1.0:
                        self.progress_cb({"type": "count_update", "a_total": a, "b_total": b})
                        last_push = time.time()
        return a if all(s.get("folder", "A") == "A" for s in sources) else b if all(s.get("folder", "A") == "B" for s in sources) else (a + b)

    def estimate_count_split(self, sources):
        a = 0
        b = 0
        for src in sources:
            p = src.get("path")
            is_file = src.get("is_file", False)
            folder = src.get("folder", "A")
            if not p:
                continue
            if is_file:
                if folder == "A":
                    a += 1
                else:
                    b += 1
            else:
                for _, _, names in os.walk(p):
                    if self.cancel_event.is_set():
                        return {"A": a, "B": b, "total": a + b}
                    if folder == "A":
                        a += len(names)
                    else:
                        b += len(names)
        return {"A": a, "B": b, "total": a + b}

    def scan_mixed_large(self, sources):
        if sqlite3 is None:
            return self.scan_mixed(sources)
        db_path = os.path.join(tempfile.gettempdir(), f"dedup_{uuid.uuid4().hex}.db")
        try:
            conn = sqlite3.connect(db_path)
        except Exception:
            return self.scan_mixed(sources)
        try:
            conn.execute("CREATE TABLE files(path TEXT, size INTEGER, mtime REAL, folder TEXT)")
            conn.execute("CREATE INDEX idx_size ON files(size)")
            batch = []
            inserted = 0
            insA = 0
            insB = 0
            last_push = time.time()
            for src in sources:
                while self.pause_event.is_set():
                    if self.cancel_event.is_set():
                        conn.commit()
                        return []
                    time.sleep(0.1)
                p = src.get("path")
                folder = src.get("folder", "A")
                is_file = src.get("is_file", False)
                if not p:
                    continue
                if is_file:
                    try:
                        st = os.stat(p)
                        batch.append((p, st.st_size, st.st_mtime, folder))
                        if folder == "A":
                            insA += 1
                        else:
                            insB += 1
                    except Exception:
                        pass
                else:
                    if not self._probe_access(p, timeout=10):
                        self.progress_cb({"type": "progress", "percent": 1, "status": f"路径不可访问或响应超时，已跳过: {p}", "a_collected": insA, "b_collected": insB, "a_total": self.est_A, "b_total": self.est_B, "stage": "scan", "stage_percent": int((insA + insB) * 100 / max(1, self.total_estimate))})
                        continue
                    for root, _, names in os.walk(p):
                        if self.cancel_event.is_set():
                            conn.commit()
                            return []
                        for n in names:
                            fp = os.path.join(root, n)
                            try:
                                st = os.stat(fp)
                                batch.append((fp, st.st_size, st.st_mtime, folder))
                                if folder == "A":
                                    insA += 1
                                else:
                                    insB += 1
                            except Exception:
                                pass
                            if len(batch) >= 2000:
                                conn.executemany("INSERT INTO files(path,size,mtime,folder) VALUES(?,?,?,?)", batch)
                                conn.commit()
                                inserted += len(batch)
                                batch.clear()
                now = time.time()
                if (insA + insB) <= 25 or (insA + insB) % 1000 == 0 or (now - last_push) >= 1.0:
                    last_push = now
                    total_cur = max(1, self.total_estimate)
                    pct = min(50, int((insA + insB) * 50 / total_cur))
                    self.progress_cb({"type": "progress", "percent": pct, "status": f"统计中: {p}", "a_collected": insA, "b_collected": insB, "a_total": self.est_A, "b_total": self.est_B, "stage": "scan", "stage_percent": min(100, int((insA + insB) * 100 / total_cur))})
            if batch:
                conn.executemany("INSERT INTO files(path,size,mtime,folder) VALUES(?,?,?,?)", batch)
                conn.commit()
                inserted += len(batch)
                batch.clear()
            total_cur = max(1, self.total_estimate)
            pct = min(50, int((insA + insB) * 50 / total_cur))
            self.progress_cb({"type": "progress", "percent": pct, "status": "统计中", "a_collected": insA, "b_collected": insB, "a_total": self.est_A, "b_total": self.est_B, "stage": "scan", "stage_percent": min(100, int((insA + insB) * 100 / total_cur))})
            prep_running = True
            def _prep_heartbeat():
                while prep_running and not self.cancel_event.is_set():
                    try:
                        time.sleep(2.0)
                        self.progress_cb({"type": "progress", "percent": pct, "status": "准备MD5 心跳", "stage": "scan", "stage_percent": min(100, int((insA + insB) * 100 / total_cur))})
                    except Exception:
                        pass
            prep_t = threading.Thread(target=_prep_heartbeat, daemon=True)
            try:
                prep_t.start()
            except Exception:
                pass
            if self.cancel_event.is_set():
                self._progress(pct, "已取消")
                return []
            sizes = []
            for row in conn.execute("SELECT size FROM files GROUP BY size HAVING COUNT(*)>1"):
                sizes.append(row[0])
            cur = conn.execute("SELECT SUM(cnt) FROM (SELECT COUNT(*) AS cnt FROM files GROUP BY size HAVING COUNT(*)>1)")
            row = cur.fetchone()
            total_candidates = int(row[0] or 0)
            try:
                prep_running = False
                prep_t.join(timeout=0.1)
            except Exception:
                pass
            processed = 0
            md5_bytes_total = 0
            md5_bytes_done = 0
            md5_last_push_bytes = 0
            md5_last_push_ts = time.time()
            sha_total_global = 0
            sha_done_global = 0
            duplicates = []
            for s in sizes:
                if self.cancel_event.is_set():
                    self._progress(50, "已取消")
                    return duplicates
                group = []
                for row in conn.execute("SELECT path,size,mtime,folder FROM files WHERE size=?", (s,)):
                    group.append({"path": row[0], "size": row[1], "mtime": row[2], "folder": row[3]})
                md5_map = {}
                gb = sum(fi["size"] for fi in group)
                md5_bytes_total += gb
                def _md5_job(fi):
                    return self._hash_file(fi["path"], algo="md5"), fi
                with ThreadPoolExecutor(max_workers=self.hash_workers) as ex:
                    hb_running = True
                    def _md5_heartbeat():
                        last_ts = time.time()
                        last_bytes = md5_bytes_done
                        while hb_running and not self.cancel_event.is_set():
                            try:
                                time.sleep(2.0)
                                now = time.time()
                                if (now - md5_last_push_ts) < 1.5:
                                    continue
                                speed = (md5_bytes_done - last_bytes) / max(1e-6, now - last_ts)
                                last_ts = now
                                last_bytes = md5_bytes_done
                                self.progress_cb({"type": "progress", "percent": 50 + int(processed * 25 / max(1, total_candidates)), "status": "MD5 心跳", "stage": "md5", "stage_percent": min(100, int(processed * 100 / max(1, total_candidates))), "stage_done": processed, "stage_total": total_candidates, "bytes_done": md5_bytes_done, "bytes_total": md5_bytes_total, "speed_mbps": speed / (1024 * 1024)})
                            except Exception:
                                pass
                    hb_t = threading.Thread(target=_md5_heartbeat, daemon=True)
                    try:
                        hb_t.start()
                    except Exception:
                        pass
                    if self.cancel_event.is_set():
                        break
                    futs = [ex.submit(_md5_job, fi) for fi in group]
                    for fut in as_completed(futs):
                        if self.cancel_event.is_set():
                            break
                        try:
                            h, fi = fut.result()
                        except Exception:
                            h = None
                        if h is None:
                            continue
                        md5_map.setdefault(h, []).append(fi)
                        processed += 1
                        md5_bytes_done += fi["size"]
                        now = time.time()
                        if total_candidates > 0 and (processed % 50 == 0 or (now - md5_last_push_ts) >= 1.0):
                            md5_last_push_ts = now
                            speed = (md5_bytes_done - md5_last_push_bytes) / max(1e-6, now - md5_last_push_ts)
                            md5_last_push_bytes = md5_bytes_done
                            self.progress_cb({"type": "progress", "percent": 50 + int(processed * 25 / total_candidates), "status": f"MD5 {fi['path']}", "stage": "md5", "stage_percent": min(100, int(processed * 100 / max(1, total_candidates))), "stage_done": processed, "stage_total": total_candidates, "bytes_done": md5_bytes_done, "bytes_total": md5_bytes_total, "speed_mbps": speed / (1024 * 1024)})
                    try:
                        hb_running = False
                        hb_t.join(timeout=0.1)
                    except Exception:
                        pass
                for md5, candidates in md5_map.items():
                    if len(candidates) < 2:
                        continue
                    sha_map = {}
                    sha_total = len(candidates)
                    sha_done = 0
                    sha_bytes_total = sum(fi["size"] for fi in candidates)
                    sha_bytes_done = 0
                    sha_last_push_ts = time.time()
                    sha_last_push_bytes = 0
                    sha_total_global += sha_total
                    def _sha_job(fi):
                        return self._hash_file(fi["path"], algo="sha256"), fi
                    with ThreadPoolExecutor(max_workers=self.hash_workers) as ex:
                        hb_running = True
                        def _sha_heartbeat():
                            last_ts = time.time()
                            last_bytes = sha_bytes_done
                            while hb_running and not self.cancel_event.is_set():
                                try:
                                    time.sleep(2.0)
                                    now = time.time()
                                    if (now - sha_last_push_ts) < 1.5:
                                        continue
                                    speed = (sha_bytes_done - last_bytes) / max(1e-6, now - last_ts)
                                    last_ts = now
                                    last_bytes = sha_bytes_done
                                    self.progress_cb({"type": "progress", "percent": 75 + int(sha_done_global * 25 / max(1, sha_total_global)), "status": "SHA 心跳", "stage": "sha", "stage_percent": min(100, int(sha_done * 100 / max(1, sha_total))), "stage_done": sha_done, "stage_total": sha_total, "bytes_done": sha_bytes_done, "bytes_total": sha_bytes_total, "speed_mbps": speed / (1024 * 1024)})
                                except Exception:
                                    pass
                        hb_t = threading.Thread(target=_sha_heartbeat, daemon=True)
                        try:
                            hb_t.start()
                        except Exception:
                            pass
                        if self.cancel_event.is_set():
                            break
                        futs2 = [ex.submit(_sha_job, fi) for fi in candidates]
                        for fut in as_completed(futs2):
                            if self.cancel_event.is_set():
                                break
                            try:
                                sh, fi = fut.result()
                            except Exception:
                                sh = None
                            if sh is None:
                                continue
                            sha_map.setdefault(sh, []).append(fi)
                            sha_done += 1
                            sha_done_global += 1
                            sha_bytes_done += fi["size"]
                            now = time.time()
                            if total_candidates > 0 and (sha_done % 50 == 0 or (now - sha_last_push_ts) >= 1.0):
                                speed = (sha_bytes_done - sha_last_push_bytes) / max(1e-6, now - sha_last_push_ts)
                                sha_last_push_ts = now
                                sha_last_push_bytes = sha_bytes_done
                                self.progress_cb({"type": "progress", "percent": 75 + int(sha_done_global * 25 / max(1, sha_total_global)), "status": f"SHA256 {fi['path']}", "stage": "sha", "stage_percent": min(100, int(sha_done * 100 / max(1, sha_total))), "stage_done": sha_done, "stage_total": sha_total, "bytes_done": sha_bytes_done, "bytes_total": sha_bytes_total, "speed_mbps": speed / (1024 * 1024)})
                        try:
                            hb_running = False
                            hb_t.join(timeout=0.1)
                        except Exception:
                            pass
                    for sh, finals in sha_map.items():
                        if len(finals) > 1:
                            grp = {"files": finals, "md5": md5, "sha256": sh}
                            duplicates.append(grp)
                            try:
                                self.progress_cb({"type": "dup_group", "group": grp})
                            except Exception:
                                pass
            self._progress(100, "完成")
            return duplicates
        finally:
            try:
                conn.close()
            except Exception:
                pass
            try:
                if os.path.exists(db_path):
                    os.remove(db_path)
            except Exception:
                pass

    def recommend_keep(self, group, strategy: RecommendStrategy, preferred_folder="B"):
        fs = list(group["files"]) if isinstance(group, dict) else list(group)
        if strategy == RecommendStrategy.PREFER_FOLDER:
            for fi in fs:
                if fi.get("folder") == preferred_folder:
                    return fi.get("path")
        if strategy == RecommendStrategy.LARGEST:
            fi = max(fs, key=lambda x: x.get("size", 0))
            return fi.get("path")
        if strategy == RecommendStrategy.NEWEST:
            fi = max(fs, key=lambda x: x.get("mtime", 0))
            return fi.get("path")
        if strategy == RecommendStrategy.SHORTEST_PATH:
            fi = min(fs, key=lambda x: len(x.get("path", "")))
            return fi.get("path")
        fi = fs[0]
        return fi.get("path")

    def _update_progress(self, processed, total, status):
        if total <= 0:
            percent = 0
        else:
            percent = max(1, min(100, int(processed * 100 / (total * 2))))
        self.progress_cb({"type": "progress", "percent": percent, "status": status})

    def _hash_file(self, path, algo="md5", chunk_size=8 * 1024 * 1024):
        if self.cache:
            try:
                st = os.stat(path)
                cached = self.cache.get(path, st.st_size, st.st_mtime, algo)
                if cached:
                    self.cache.touch(path)
                    return cached
            except Exception:
                pass
        h = hashlib.md5() if algo == "md5" else hashlib.sha256()
        try:
            with open(path, "rb") as f:
                while True:
                    if self.pause_event.is_set():
                        time.sleep(0.1)
                    if self.cancel_event.is_set():
                        break
                    b = f.read(chunk_size)
                    if not b:
                        break
                    h.update(b)
        except (OSError, IOError):
            return None
        val = h.hexdigest()
        if self.cache:
            try:
                st = os.stat(path)
                self.cache.put(path, st.st_size, st.st_mtime, algo, val)
            except Exception:
                pass
        return val

    def scan_mixed_large_concurrent(self, a_sources, b_sources):
        if sqlite3 is None:
            return self.scan_mixed(a_sources + b_sources)
        db_path = os.path.join(tempfile.gettempdir(), f"dedup_{uuid.uuid4().hex}.db")
        try:
            conn = sqlite3.connect(db_path, check_same_thread=False)
        except Exception:
            return self.scan_mixed(a_sources + b_sources)
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("CREATE TABLE files(path TEXT, size INTEGER, mtime REAL, folder TEXT)")
            conn.execute("CREATE INDEX idx_size ON files(size)")
            q = queue.Queue(maxsize=10000)
            done = threading.Event()
            counts_lock = threading.Lock()
            self.collected_A = 0
            self.collected_B = 0
            last_push = time.time()
            def writer():
                batch = []
                while not done.is_set() or not q.empty():
                    try:
                        item = q.get(timeout=0.5)
                    except Exception:
                        continue
                    batch.append(item)
                    if len(batch) >= 2000:
                        try:
                            conn.executemany("INSERT INTO files(path,size,mtime,folder) VALUES(?,?,?,?)", batch)
                            conn.commit()
                        except Exception:
                            pass
                        batch.clear()
                if batch:
                    try:
                        conn.executemany("INSERT INTO files(path,size,mtime,folder) VALUES(?,?,?,?)", batch)
                        conn.commit()
                    except Exception:
                        pass
            def scan_sources(sources, folder):
                nonlocal last_push
                for src in sources:
                    while self.pause_event.is_set():
                        if self.cancel_event.is_set():
                            return
                        time.sleep(0.1)
                    p = src.get("path")
                    is_file = src.get("is_file", False)
                    if not p:
                        continue
                    if is_file:
                        try:
                            st = os.stat(p)
                            q.put((p, st.st_size, st.st_mtime, folder))
                            with counts_lock:
                                if folder == "A":
                                    self.collected_A += 1
                                else:
                                    self.collected_B += 1
                        except Exception:
                            pass
                        now = time.time()
                        if (self.collected_A + self.collected_B) <= 25 or (self.collected_A + self.collected_B) % 1000 == 0 or (now - last_push) >= 1.0:
                            last_push = now
                            total_cur = max(1, self.total_estimate)
                            pct = min(50, int((self.collected_A + self.collected_B) * 50 / total_cur))
                            self.progress_cb({"type": "progress", "percent": pct, "status": f"统计中: {p}", "a_collected": self.collected_A, "b_collected": self.collected_B, "a_total": self.est_A, "b_total": self.est_B, "stage": "scan", "stage_percent": int((self.collected_A + self.collected_B) * 100 / total_cur)})
                    else:
                        if not self._probe_access(p, timeout=10):
                            total_cur = max(1, self.total_estimate)
                            pct = min(50, int((self.collected_A + self.collected_B) * 50 / total_cur))
                            self.progress_cb({"type": "progress", "percent": pct, "status": f"路径不可访问或响应超时，已跳过: {p}", "a_collected": self.collected_A, "b_collected": self.collected_B, "a_total": self.est_A, "b_total": self.est_B, "stage": "scan", "stage_percent": int((self.collected_A + self.collected_B) * 100 / total_cur)})
                            continue
                        stack = [p]
                        while stack:
                            if self.cancel_event.is_set():
                                return
                            while self.pause_event.is_set():
                                if self.cancel_event.is_set():
                                    return
                                time.sleep(0.1)
                            root = stack.pop()
                            if not self._probe_access(root, timeout=6):
                                continue
                            try:
                                with os.scandir(root) as it:
                                    for ent in it:
                                        if ent.is_file(follow_symlinks=False):
                                            fp = ent.path
                                            try:
                                                st = ent.stat(follow_symlinks=False)
                                                q.put((fp, st.st_size, st.st_mtime, folder))
                                                with counts_lock:
                                                    if folder == "A":
                                                        self.collected_A += 1
                                                    else:
                                                        self.collected_B += 1
                                            except Exception:
                                                pass
                                            now = time.time()
                                            if (self.collected_A + self.collected_B) <= 25 or (self.collected_A + self.collected_B) % 1000 == 0 or (now - last_push) >= 1.0:
                                                last_push = now
                                                total_cur = max(1, self.total_estimate)
                                                pct = min(50, int((self.collected_A + self.collected_B) * 50 / total_cur))
                                                self.progress_cb({"type": "progress", "percent": pct, "status": f"统计中: {fp}", "a_collected": self.collected_A, "b_collected": self.collected_B, "a_total": self.est_A, "b_total": self.est_B, "stage": "scan", "stage_percent": int((self.collected_A + self.collected_B) * 100 / total_cur)})
                                        elif ent.is_dir(follow_symlinks=False):
                                            stack.append(ent.path)
                            except Exception:
                                pass
            wt = threading.Thread(target=writer, daemon=True)
            wt.start()
            ta = threading.Thread(target=scan_sources, args=(a_sources, "A"), daemon=True)
            tb = threading.Thread(target=scan_sources, args=(b_sources, "B"), daemon=True)
            ta.start()
            tb.start()
            ta.join()
            tb.join()
            done.set()
            wt.join()
            total_cur = max(1, self.total_estimate)
            pct = min(50, int((self.collected_A + self.collected_B) * 50 / total_cur))
            self.progress_cb({"type": "progress", "percent": pct, "status": "统计中", "a_collected": self.collected_A, "b_collected": self.collected_B, "a_total": self.est_A, "b_total": self.est_B, "stage": "scan", "stage_percent": int((self.collected_A + self.collected_B) * 100 / total_cur)})
            prep_running = True
            def _prep_heartbeat2():
                while prep_running and not self.cancel_event.is_set():
                    try:
                        time.sleep(2.0)
                        self.progress_cb({"type": "progress", "percent": pct, "status": "准备MD5 心跳", "stage": "scan", "stage_percent": int((self.collected_A + self.collected_B) * 100 / total_cur)})
                    except Exception:
                        pass
            prep_t2 = threading.Thread(target=_prep_heartbeat2, daemon=True)
            try:
                prep_t2.start()
            except Exception:
                pass
            if self.cancel_event.is_set():
                self._progress(pct, "已取消")
                return []
            sizes = []
            for row in conn.execute("SELECT size FROM files GROUP BY size HAVING COUNT(*)>1"):
                sizes.append(row[0])
            cur = conn.execute("SELECT SUM(cnt) FROM (SELECT COUNT(*) AS cnt FROM files GROUP BY size HAVING COUNT(*)>1)")
            row = cur.fetchone()
            total_candidates = int(row[0] or 0)
            try:
                prep_running = False
                prep_t2.join(timeout=0.1)
            except Exception:
                pass
            processed = 0
            md5_bytes_total = 0
            md5_bytes_done = 0
            md5_last_push_ts = time.time()
            md5_last_push_bytes = 0
            sha_total_global = 0
            sha_done_global = 0
            duplicates = []
            for s in sizes:
                if self.cancel_event.is_set():
                    self._progress(50, "已取消")
                    return duplicates
                group = []
                for row in conn.execute("SELECT path,size,mtime,folder FROM files WHERE size=?", (s,)):
                    group.append({"path": row[0], "size": row[1], "mtime": row[2], "folder": row[3]})
                md5_map = {}
                gb = sum(fi["size"] for fi in group)
                md5_bytes_total += gb
                def _md5_job(fi):
                    return self._hash_file(fi["path"], algo="md5"), fi
                net = any((s.get("path", "").startswith("\\\\") for s in (a_sources + b_sources)))
                workers_eff = min(self.hash_workers, 8) if net else self.hash_workers
                with ThreadPoolExecutor(max_workers=workers_eff) as ex:
                    hb_running = True
                    def _md5_heartbeat():
                        last_ts = time.time()
                        last_bytes = md5_bytes_done
                        while hb_running and not self.cancel_event.is_set():
                            try:
                                time.sleep(2.0)
                                now = time.time()
                                if (now - md5_last_push_ts) < 1.5:
                                    continue
                                speed = (md5_bytes_done - last_bytes) / max(1e-6, now - last_ts)
                                last_ts = now
                                last_bytes = md5_bytes_done
                                self.progress_cb({
                                    "type": "progress",
                                    "percent": 50 + int(processed * 25 / max(1, total_candidates)),
                                    "status": "MD5 心跳",
                                    "stage": "md5",
                                    "stage_percent": int(processed * 100 / max(1, total_candidates)),
                                    "stage_done": processed,
                                    "stage_total": total_candidates,
                                    "bytes_done": md5_bytes_done,
                                    "bytes_total": md5_bytes_total,
                                    "speed_mbps": speed / (1024 * 1024)
                                })
                            except Exception:
                                pass
                    hb_t = threading.Thread(target=_md5_heartbeat, daemon=True)
                    try:
                        hb_t.start()
                    except Exception:
                        pass
                    if self.cancel_event.is_set():
                        break
                    futs = [ex.submit(_md5_job, fi) for fi in group]
                    for fut in as_completed(futs):
                        if self.cancel_event.is_set():
                            break
                        try:
                            h, fi = fut.result()
                        except Exception:
                            h = None
                        if h is None:
                            continue
                        md5_map.setdefault(h, []).append(fi)
                        processed += 1
                        md5_bytes_done += fi["size"]
                        now = time.time()
                        if total_candidates > 0 and (processed % 50 == 0 or (now - md5_last_push_ts) >= 1.0):
                            speed = (md5_bytes_done - md5_last_push_bytes) / max(1e-6, now - md5_last_push_ts)
                            md5_last_push_ts = now
                            md5_last_push_bytes = md5_bytes_done
                            self.progress_cb({
                                "type": "progress",
                                "percent": 50 + int(processed * 25 / total_candidates),
                                "status": f"MD5 {fi['path']}",
                                "stage": "md5",
                                "stage_percent": int(processed * 100 / max(1, total_candidates)),
                                "stage_done": processed,
                                "stage_total": total_candidates,
                                "bytes_done": md5_bytes_done,
                                "bytes_total": md5_bytes_total,
                                "speed_mbps": speed / (1024 * 1024)
                            })
                    try:
                        hb_running = False
                        hb_t.join(timeout=0.1)
                    except Exception:
                        pass
                for md5, candidates in md5_map.items():
                    if len(candidates) < 2:
                        continue
                    sha_map = {}
                    sha_total = len(candidates)
                    sha_done = 0
                    sha_bytes_total = sum(fi["size"] for fi in candidates)
                    sha_bytes_done = 0
                    sha_last_push_ts = time.time()
                    sha_last_push_bytes = 0
                    sha_total_global += sha_total
                    def _sha_job(fi):
                        return self._hash_file(fi["path"], algo="sha256"), fi
                    with ThreadPoolExecutor(max_workers=workers_eff) as ex:
                        hb_running = True
                        def _sha_heartbeat():
                            last_ts = time.time()
                            last_bytes = sha_bytes_done
                            while hb_running and not self.cancel_event.is_set():
                                try:
                                    time.sleep(2.0)
                                    now = time.time()
                                    if (now - sha_last_push_ts) < 1.5:
                                        continue
                                    speed = (sha_bytes_done - last_bytes) / max(1e-6, now - last_ts)
                                    last_ts = now
                                    last_bytes = sha_bytes_done
                                    self.progress_cb({
                                        "type": "progress",
                                        "percent": 75 + int(sha_done_global * 25 / max(1, sha_total_global)),
                                        "status": "SHA 心跳",
                                        "stage": "sha",
                                        "stage_percent": int(sha_done * 100 / max(1, sha_total)),
                                        "stage_done": sha_done,
                                        "stage_total": sha_total,
                                        "bytes_done": sha_bytes_done,
                                        "bytes_total": sha_bytes_total,
                                        "speed_mbps": speed / (1024 * 1024)
                                    })
                                except Exception:
                                    pass
                        hb_t = threading.Thread(target=_sha_heartbeat, daemon=True)
                        try:
                            hb_t.start()
                        except Exception:
                            pass
                        if self.cancel_event.is_set():
                            break
                        futs2 = [ex.submit(_sha_job, fi) for fi in candidates]
                        for fut in as_completed(futs2):
                            if self.cancel_event.is_set():
                                break
                            try:
                                sh, fi = fut.result()
                            except Exception:
                                sh = None
                            if sh is None:
                                continue
                            sha_map.setdefault(sh, []).append(fi)
                            sha_done += 1
                            sha_done_global += 1
                            sha_bytes_done += fi["size"]
                            now = time.time()
                            if total_candidates > 0 and (sha_done % 50 == 0 or (now - sha_last_push_ts) >= 1.0):
                                speed = (sha_bytes_done - sha_last_push_bytes) / max(1e-6, now - sha_last_push_ts)
                                sha_last_push_ts = now
                                sha_last_push_bytes = sha_bytes_done
                                self.progress_cb({
                                    "type": "progress",
                                    "percent": 75 + int(sha_done_global * 25 / max(1, sha_total_global)),
                                    "status": f"SHA256 {fi['path']}",
                                    "stage": "sha",
                                    "stage_percent": int(sha_done * 100 / max(1, sha_total)),
                                    "stage_done": sha_done,
                                    "stage_total": sha_total,
                                    "bytes_done": sha_bytes_done,
                                    "bytes_total": sha_bytes_total,
                                    "speed_mbps": speed / (1024 * 1024)
                                })
                        try:
                            hb_running = False
                            hb_t.join(timeout=0.1)
                        except Exception:
                            pass
                    for sh, finals in sha_map.items():
                        if len(finals) > 1:
                            grp = {"files": finals, "md5": md5, "sha256": sh}
                            duplicates.append(grp)
                            try:
                                self.progress_cb({"type": "dup_group", "group": grp})
                            except Exception:
                                pass
            self._progress(100, "完成")
            return duplicates
        finally:
            try:
                conn.close()
            except Exception:
                pass
            try:
                if os.path.exists(db_path):
                    os.remove(db_path)
            except Exception:
                pass
