#!/usr/bin/env python3
"""Copy finished Rapport transcripts to the SSD as Markdown: Voice Notes/YYYY/YYYY-MM/<date time - title>.md

Only ever writes inside "Voice Notes" on the SSD. Reads the Rapport database read-only.
- A note is rewritten only when its transcript, title or speaker names change in Rapport.
- A note you edited on the SSD is never overwritten; one you deleted or moved is not recreated (--restore does that).
- Recordings are tracked by audio checksum, because the database can reuse ids after a deletion.
"""
import argparse, fcntl, hashlib, json, os, re, sqlite3, sys
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
VOLUME = Path("/Volumes/T7 Shield")
FOLDER = "Voice Notes"


def log(msg, logfile):
    """Append one line, but do not repeat the same message every minute."""
    try:
        last = logfile.read_text().splitlines()[-1].split("  ", 1)[-1] if logfile.exists() else ""
    except (OSError, IndexError):
        last = ""
    if msg != last:
        with logfile.open("a") as f:
            f.write(f"{datetime.now():%Y-%m-%d %H:%M:%S}  {msg}\n")


def open_db(path):
    """Read-only. When Rapport is stopped there is no -wal file, and SQLite then needs immutable=1."""
    uri = path.resolve().as_uri()
    def connect(query):
        c = sqlite3.connect(f"{uri}?{query}", uri=True, timeout=10)
        c.row_factory = sqlite3.Row
        c.execute("SELECT 1 FROM recordings LIMIT 1").fetchall()
        return c
    try:
        return connect("mode=ro")
    except sqlite3.OperationalError:
        if Path(f"{path}-wal").exists():
            raise
        return connect("mode=ro&immutable=1")


def save_json(path, data):
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    os.replace(tmp, path)


def clean(name):
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', " ", name)  # not allowed on exFAT
    name = re.sub(r"\s+", " ", name).strip(" .")
    while len(name.encode()) > 150:
        name = name[:-1]
    return name.strip(" .,;-")


def clock(sec):
    m, s = divmod(int(sec or 0), 60)
    return f"{m:02d}:{s:02d}"


def render(db, r):
    """-> (folder, file stem, markdown)"""
    names = {s["label"]: s["person_name"] or s["display_name"] or s["label"] for s in db.execute(
        "SELECT rs.label, rs.display_name, p.name AS person_name FROM recording_speakers rs "
        "LEFT JOIN people p ON p.id = rs.person_id WHERE rs.recording_id=?", (r["id"],))}
    segs = db.execute("SELECT speaker_label, start, text FROM segments WHERE recording_id=? ORDER BY idx", (r["id"],)).fetchall()
    who = lambda s: names.get(s["speaker_label"]) or s["speaker_label"] or "Speaker"
    speakers = list(dict.fromkeys(who(s) for s in segs))
    when = datetime.fromisoformat(r["recorded_at"] or r["imported_at"])
    opening = " ".join(" ".join(s["text"] for s in segs).split()[:6])
    title = clean(r["title"] or "") or clean(opening) or "No speech found"
    q = lambda v: json.dumps(v, ensure_ascii=False)
    source = " ".join(x for x in (r["source"] or "dji", r["transmitter"]) if x)
    lines = ["---", f"recorded_at: {when.isoformat(sep=' ', timespec='seconds')}", f"duration: {q(clock(r['duration_sec']))}",
             f"source: {q(source)}", f"audio_file: {q(r['original_name'])}", f"speakers: {q(speakers)}",
             f"rapport_id: {r['id']}", "---", "", f"# {title}", ""]
    for s in segs:
        lines += [f"**{who(s)}** [{clock(s['start'])}]: {s['text'].strip()}", ""]
    if not segs:
        lines += ["_No speech found in this recording._", ""]
    return f"{when:%Y}/{when:%Y-%m}", f"{when:%Y-%m-%d %H%M} - {title}", "\n".join(lines)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name("." + digest(path.name.encode())[:12] + ".tmp")
    with tmp.open("wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def free_path(root, folder, stem, current):
    n = 1
    while True:
        rel = f"{folder}/{stem}{f' ({n})' if n > 1 else ''}.md"
        # exFAT ignores case, so a case-only title change is still "the same file"
        if (current and rel.lower() == current.lower()) or not (root / rel).exists():
            return rel
        n += 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--library", type=Path, default=HERE.parent / "Rapport Library")
    ap.add_argument("--state", type=Path, default=HERE / "export_state.json")
    ap.add_argument("--dest", type=Path, help="write here instead of the SSD (for testing)")
    ap.add_argument("--restore", action="store_true", help="recreate notes that are missing from the SSD")
    a = ap.parse_args()
    logfile = a.state.with_name("export.log")
    lock = a.state.with_name(".export.lock").open("w")
    fcntl.flock(lock, fcntl.LOCK_EX)  # one export at a time

    if a.dest is None and not os.path.ismount(VOLUME):
        log("SSD not connected; will catch up next time", logfile)
        return 0
    root = a.dest or VOLUME / FOLDER
    state = json.loads(a.state.read_text()) if a.state.exists() else {}
    excluded = {e["sha256"] for e in state.get("excluded", [])}
    exported = state.setdefault("exported", {})
    fresh = not root.exists()
    root.mkdir(exist_ok=True)

    counts = {"new": 0, "updated": 0, "kept": 0}
    db = open_db(a.library / "library.sqlite")
    for r in db.execute("SELECT * FROM recordings WHERE status='done' ORDER BY recorded_at").fetchall():
        sha = r["sha256"]
        if sha in excluded:
            continue
        folder, stem, text = render(db, r)
        data = text.encode()
        old = exported.get(sha)
        if old is None or ((fresh or a.restore) and not (root / old["path"]).exists()):
            rel = free_path(root, folder, stem, None)
            write(root / rel, data)
            counts["new"] += 1
        else:
            if old["hash"] == digest(data) and old["name"] == f"{folder}/{stem}":
                continue
            src = root / old["path"]
            if not src.exists():
                continue  # you deleted or moved it
            if digest(src.read_bytes()) != old["hash"]:
                counts["kept"] += 1  # you edited it
                continue
            rel = free_path(root, folder, stem, old["path"])
            if rel != old["path"]:
                (root / rel).parent.mkdir(parents=True, exist_ok=True)
                os.rename(src, root / rel)
                old["path"] = rel
                save_json(a.state, state)
            write(root / rel, data)
            counts["updated"] += 1
        exported[sha] = {"path": rel, "name": f"{folder}/{stem}", "hash": digest(data), "rapport_id": r["id"]}
        save_json(a.state, state)
    db.close()
    if counts["new"] or counts["updated"]:
        log(f"{counts['new']} new, {counts['updated']} updated in {root}", logfile)
    if counts["kept"]:
        log(f"{counts['kept']} note(s) changed in Rapport but left alone because you edited them on the SSD", logfile)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:  # e.g. SSD unplugged midway: the next run catches up
        log(f"Export failed: {type(e).__name__}: {e}", HERE / "export.log")
        print(f"Export failed: {e}", file=sys.stderr)
        sys.exit(1)
