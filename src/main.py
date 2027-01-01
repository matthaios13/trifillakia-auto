"""Αναρτήσεις (τρέχει στο GitHub): στις ώρες του config παίρνει το επόμενο έτοιμο βίντεο
από την ουρά (branch "queue", που τη γεμίζει το Mac με το prepare.py) και το ανεβάζει.

  python src/main.py --check   # γράφει due=true/false (για το workflow)
  python src/main.py           # ανάρτηση αν είναι ώρα
  python src/main.py --force   # ανάρτηση τώρα
"""
import argparse
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

sys.path.insert(0, str(Path(__file__).parent))

ROOT = Path(__file__).resolve().parent.parent
STATE = ROOT / "state" / "posted.json"
QUEUE = ROOT / "queue"          # checkout του branch "queue"
LOW_QUEUE = 6                   # ειδοποίηση όταν μένουν τόσα ή λιγότερα


def load_state():
    if STATE.exists():
        return json.loads(STATE.read_text())
    return {"posted_ids": [], "log": []}


def save_state(state):
    STATE.parent.mkdir(exist_ok=True)
    STATE.write_text(json.dumps(state, ensure_ascii=False, indent=2))


def load_cfg():
    return yaml.safe_load((ROOT / "config.yaml").read_text())


def slot_times(cfg):
    """Όλες οι ώρες ανάρτησης: (ώρα, άθλημα). Ποδόσφαιρο από το schedule, μπάσκετ από το basket."""
    out = [(h, "football") for h in cfg["schedule"]["slots"]]
    bk = cfg.get("basket") or {}
    if bk.get("active"):
        out += [(h, "basketball") for h in bk.get("slots", [])]
    ss = cfg.get("sansimera") or {}
    if ss.get("active"):
        out += [(h, "sansimera") for h in ss.get("slots", [])]
    return sorted(out)


def due_slot(cfg, state, now):
    """Επιστρέφει (slot, άθλημα), π.χ. ('2026-10-14 14:00', 'football'), ή (None, None)."""
    sch = cfg["schedule"]
    done = {e["slot"] for e in state["log"] if e.get("ok")}
    for hhmm, sport in reversed(slot_times(cfg)):
        h, m = map(int, hhmm.split(":"))
        slot_time = now.replace(hour=h, minute=m, second=0, microsecond=0)
        key = slot_time.strftime("%Y-%m-%d %H:%M")
        if slot_time <= now < slot_time + timedelta(hours=sch["grace_hours"]) and key not in done:
            return key, sport
    return None, None


def item_sport(item_id):
    f = QUEUE / f"{item_id}.json"
    return json.loads(f.read_text()).get("sport", "football") if f.exists() else "football"


def pending(state):
    manifest = QUEUE / "manifest.json"
    if not manifest.exists():
        return []
    posted = set(state["posted_ids"])
    return [i for i in json.loads(manifest.read_text()) if i not in posted]


def public_url(item_id):
    """Δημόσιο link του βίντεο στο branch queue (το repository είναι δημόσιο)."""
    repo = os.environ.get("GITHUB_REPOSITORY", "matthaios13/trifillakia-auto")
    return f"https://raw.githubusercontent.com/{repo}/queue/{item_id}.mp4"


def fetch_video(item_id):
    """Μόνο για YouTube: κατεβάζει το αρχείο από το δημόσιο link."""
    import tempfile
    import requests
    path = Path(tempfile.mkdtemp()) / f"{item_id}.mp4"
    with requests.get(public_url(item_id), stream=True, timeout=300) as r:
        r.raise_for_status()
        with open(path, "wb") as f:
            for chunk in r.iter_content(1 << 20):
                f.write(chunk)
    return path


def youtube_title(meta, cfg):
    """Τίτλος Shorts με «αγκίστρι» (βλ. titles.py) + τα hashtags του config στο τέλος."""
    import brand
    if meta.get("fixed_title"):  # χειροκίνητα βίντεο με δικό τους τίτλο
        return brand.title(cfg, meta["youtube_title"])
    import titles
    tags = brand.title_tags(cfg, cfg["publish"].get("youtube_title_hashtags", ""))
    room = 100 - (len(brand.name(cfg)) + 3 if (cfg.get("retro_brand") or {}).get("title_prefix") else 0)
    return brand.title(cfg, titles.youtube_title(meta, tags, limit=room))


def paid(meta, cfg):
    """Σήμανση πληρωμένης προώθησης μόνο αν το βίντεο έχει Elabet μέσα (παλιά βίντεο της ουράς: ναι)."""
    s = meta.get("sponsor")
    return True if s is None else bool(s)


def from_queue_history(item_id, ext):
    """Παίρνει ένα αρχείο από το ιστορικό του branch queue (για βίντεο που έχουν ήδη αναρτηθεί)."""
    commits = subprocess.run(["git", "-C", str(QUEUE), "rev-list", "HEAD", "--", f"{item_id}{ext}"],
                             capture_output=True, text=True, check=True).stdout.split()
    for c in commits:
        r = subprocess.run(["git", "-C", str(QUEUE), "show", f"{c}:{item_id}{ext}"], capture_output=True)
        if r.returncode == 0:
            return r.stdout
    raise RuntimeError(f"Δεν βρέθηκε το {item_id}{ext} στο ιστορικό της ουράς")


def youtube_repost(cfg, state, item_id):
    import tempfile
    import publish
    entry = next((e for e in reversed(state["log"]) if e.get("source_id") == item_id and e.get("ok")), None)
    if not entry:
        sys.exit(f"Δεν βρέθηκε ανάρτηση για {item_id}")
    if entry.get("yt_id"):
        sys.exit(f"Έχει ήδη ανέβει στο YouTube: {entry['youtube']}")
    meta = json.loads(from_queue_history(item_id, ".json"))
    path = Path(tempfile.mkdtemp()) / f"{item_id}.mp4"
    path.write_bytes(from_queue_history(item_id, ".mp4"))
    pub = cfg["publish"]
    yt_id = publish.youtube_upload(path, youtube_title(meta, cfg), meta["full_description"],
                                   privacy="private", paid_promotion=paid(meta, cfg))
    entry.update(youtube=f"https://youtube.com/shorts/{yt_id}", yt_id=yt_id,
                 yt_uploaded=datetime.now(ZoneInfo("UTC")).isoformat(),
                 yt_state="pending" if pub.get("youtube_auto_public") else "private")
    print(f"YouTube (ιδιωτικό): {entry['youtube']}  ← {meta['source_title']}")


def facebook_repost(cfg, state, item_id):
    """Ξαναδοκιμάζει ΜΟΝΟ το Facebook για βίντεο που βγήκε αλλού αλλά απέτυχε εκεί."""
    import brand
    import publish
    entry = next((e for e in reversed(state["log"]) if e.get("source_id") == item_id and e.get("ok")), None)
    if not entry:
        sys.exit(f"Δεν βρέθηκε ανάρτηση για {item_id}")
    if entry.get("facebook"):
        sys.exit(f"Έχει ήδη ανέβει στο Facebook: {entry['facebook']}")
    meta = json.loads(from_queue_history(item_id, ".json"))
    text = f"{brand.title(cfg, meta['youtube_title'].replace(' #shorts', ''))}\n\n{meta['full_description']}"
    entry["facebook"] = publish.facebook_reel_upload(public_url(item_id), text)
    entry["errors"] = [e for e in entry.get("errors", []) if not e.startswith("Facebook:")]
    print("Facebook:", entry["facebook"])


def show_short(cfg, state, item_id):
    """Short από εκπομπή (shorts-tool στο Mac): το mp4+json είναι στο branch «shows».
    Ανεβαίνει ιδιωτικό και γίνεται δημόσιο από τον έλεγχο YouTube (όπως τα ρετρό)."""
    import tempfile
    import requests
    import publish
    if any(e.get("source_id") == f"show:{item_id}" and e.get("yt_id") for e in state["log"]):
        sys.exit(f"Έχει ήδη ανέβει: {item_id}")
    repo = os.environ.get("GITHUB_REPOSITORY", "matthaios13/trifillakia-auto")
    base = f"https://raw.githubusercontent.com/{repo}/shows/{item_id}"
    meta = requests.get(base + ".json", timeout=60).json()
    path = Path(tempfile.mkdtemp()) / f"{item_id}.mp4"
    with requests.get(meta.get("video_url") or base + ".mp4", stream=True, timeout=1800, allow_redirects=True) as r:
        r.raise_for_status()
        with open(path, "wb") as f:
            for chunk in r.iter_content(1 << 20):
                f.write(chunk)
    pub = cfg["publish"]
    yt_id = publish.youtube_upload(path, meta["youtube_title"], meta["description"], privacy="private",
                                   paid_promotion=bool(meta.get("sponsor", True)), tags=meta.get("tags"))
    state["log"].append({"slot": f"show {item_id}", "kind": "show_short", "source_id": f"show:{item_id}",
                         "source_title": meta.get("show", ""), "title": meta["youtube_title"], "ok": False,
                         "youtube": f"https://youtube.com/shorts/{yt_id}", "yt_id": yt_id,
                         "yt_uploaded": datetime.now(ZoneInfo("UTC")).isoformat(),
                         "yt_state": "pending" if pub.get("youtube_auto_public") and not meta.get("hold") else "private"})
    print(f"YouTube (ιδιωτικό): https://youtube.com/shorts/{yt_id}  ← {meta['youtube_title']}")


def tiktok_repost(cfg, state, item_id):
    """Ξαναστέλνει στα πρόχειρα του TikTok ένα βίντεο που έχει ήδη ανέβει (ρετρό)."""
    import tempfile
    import publish
    entry = next((e for e in reversed(state["log"]) if e.get("source_id") == item_id and e.get("ok")), None)
    if not entry:
        sys.exit(f"Δεν βρέθηκε ανάρτηση για {item_id}")
    path = Path(tempfile.mkdtemp()) / f"{item_id}.mp4"
    path.write_bytes(from_queue_history(item_id, ".mp4"))
    pub = cfg["publish"]
    caption = entry.get("tiktok_caption") or entry.get("title", "")
    entry["tiktok"] = publish.tiktok_upload(path, caption, pub.get("tiktok_mode", "inbox"))
    entry["tiktok_at"] = datetime.now(ZoneInfo("UTC")).isoformat()
    entry["tiktok_caption"] = caption
    print(f"{entry['tiktok']}  ← {entry.get('title')}")


def tiktok_backlog(cfg, state, now):
    """Ένα παλιό ρετρό στο TikTok όταν είναι η ώρα κάποιου slot του tiktok_backlog (π.χ. 12:00, 17:00)."""
    import tempfile
    import requests
    import publish
    pub = cfg["publish"]
    bl = pub.get("tiktok_backlog") or {}
    if not (bl.get("active") and pub.get("tiktok") and os.environ.get("TIKTOK_PUSH_KEY")):
        print("TikTok παλιά: ανενεργό.")
        return
    done = set(state.setdefault("tt_backlog_done", []))
    slot = None
    for hhmm in bl.get("slots", []):
        h, m = map(int, hhmm.split(":"))
        t = now.replace(hour=h, minute=m, second=0, microsecond=0)
        key = t.strftime("%Y-%m-%d %H:%M")
        if t <= now < t + timedelta(hours=cfg["schedule"]["grace_hours"]) and key not in done:
            slot = key
            break
    if not slot:
        print("TikTok παλιά: δεν είναι ώρα.")
        return
    # Το παλιότερο ρετρό που δεν έχει πάει ακόμα στο TikTok (όχι Drive).
    cands = [e for e in state["log"] if e.get("ok") and not e.get("tiktok") and "drive" not in str(e.get("slot", ""))
             and not str(e.get("source_id", "")).startswith("drive-") and e.get("sport", "football") == "football"]
    for e in cands:
        item_id = e["source_id"]
        path = Path(tempfile.mkdtemp()) / f"{item_id}.mp4"
        try:
            meta = json.loads(from_queue_history(item_id, ".json"))
            path.write_bytes(from_queue_history(item_id, ".mp4"))
            caption = f"{meta['youtube_title'].replace(' #shorts', '')}\n\n{meta['full_description']}"
        except Exception:
            # Η ουρά καθαρίζεται κάθε εβδομάδα: το βίντεο από το δικό μας Instagram Reel.
            try:
                if not e.get("instagram"):
                    raise RuntimeError("δεν έχει Instagram")
                r = requests.get(publish.instagram_video_url(e["instagram"]), timeout=300)
                r.raise_for_status()
                path.write_bytes(r.content)
            except Exception as ex:
                e["tiktok"] = f"παράλειψη: {ex}"
                continue
            tags = cfg["hashtags"]["football"]
            caption = f"{e.get('title', '').replace(' #shorts', '')}\n\n{cfg.get('footer', '')}\n{tags}"
        caption = f"{caption} {pub.get('tiktok_hashtags', '')}".strip()[:2200]
        e["tiktok_caption"] = caption
        e["tiktok"] = publish.tiktok_upload(path, caption, pub.get("tiktok_mode", "inbox"))
        e["tiktok_at"] = datetime.now(ZoneInfo("UTC")).isoformat()
        e["tiktok_backlog"] = slot
        state["tt_backlog_done"].append(slot)
        print(f"[{slot}] TikTok (παλιό): {e['tiktok']}  ← {e.get('title')}")
        left = len(cands) - cands.index(e) - 1
        print(f"Απομένουν {left} παλιά ρετρό για το TikTok.")
        return
    state["tt_backlog_done"].append(slot)
    print("TikTok παλιά: δεν απέμεινε κανένα.")


def open_issue(title, body):
    """Issue στο GitHub = email σε σένα."""
    if not os.environ.get("GITHUB_ACTIONS"):
        print(title, body)
        return
    subprocess.run(["gh", "issue", "create", "--title", title, "--body", body])


def review_youtube(cfg, state):
    """Ιδιωτικά βίντεο YouTube που ανέβηκαν πριν από ≥ N λεπτά: αν είναι καθαρά γίνονται δημόσια,
    αλλιώς μένουν ιδιωτικά και έρχεται ειδοποίηση."""
    pub = cfg["publish"]
    if not pub.get("youtube") or not pub.get("youtube_auto_public"):
        return False
    import publish
    now = datetime.now(ZoneInfo("UTC"))
    min_wait = timedelta(minutes=pub.get("youtube_review_minutes", 30))
    changed = False
    for e in state["log"]:
        if e.get("yt_state") != "pending":
            continue
        uploaded = datetime.fromisoformat(e["yt_uploaded"])
        if now - uploaded < min_wait:
            continue
        try:
            verdict, why = publish.youtube_check(e["yt_id"])
        except Exception as ex:
            print(f"YouTube έλεγχος {e['yt_id']}: σφάλμα {ex}")
            continue
        if verdict == "wait" and now - uploaded < timedelta(hours=48):
            print(f"YouTube {e['yt_id']}: {why} — ξανακοιτάζω αργότερα")
            continue
        if verdict == "ok":
            publish.youtube_make_public(e["yt_id"])
            e["yt_state"] = "public"
            print(f"YouTube {e['yt_id']}: καθαρό → ΔΗΜΟΣΙΟ")
        else:
            e["yt_state"] = "held"
            e["yt_reason"] = why
            open_issue(f"YouTube: έμεινε ιδιωτικό — {e['source_title']}",
                       f"Το βίντεο https://youtube.com/shorts/{e['yt_id']} δεν έγινε δημόσιο.\n"
                       f"Λόγος: {why}\n\nΔες το στο YouTube Studio → Περιεχόμενο.")
            print(f"YouTube {e['yt_id']}: ΚΡΑΤΙΕΤΑΙ ιδιωτικό ({why})")
        changed = True
    return changed


def notify_low_queue(left, sport="football"):
    """Ανοίγει issue στο GitHub (έρχεται email) όταν η ουρά αδειάζει."""
    if sport == "sansimera" or left > (LOW_QUEUE if sport == "football" else 4) or not os.environ.get("GITHUB_ACTIONS"):
        return
    title = "Η ουρά βίντεο αδειάζει — άνοιξε το Mac" + (" (μπάσκετ)" if sport == "basketball" else "")
    open_issues = subprocess.run(["gh", "issue", "list", "--state", "open", "--search", title, "--json", "number"],
                                 capture_output=True, text=True).stdout
    if open_issues.strip() in ("", "[]"):
        subprocess.run(["gh", "issue", "create", "--title", title, "--body",
                        f"Έχουν μείνει {left} έτοιμα βίντεο. Άνοιξε το Mac για να ετοιμάσει καινούρια."])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--sport", choices=["football", "basketball", "sansimera"], default="football", help="με --force")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--review", action="store_true")
    ap.add_argument("--youtube-check", action="store_true")
    ap.add_argument("--facebook-check", action="store_true")
    ap.add_argument("--facebook-repost", metavar="ID", help="ξανά μόνο στο Facebook")
    ap.add_argument("--youtube-repost", metavar="ID", help="ανέβασε στο YouTube ένα βίντεο που έχει ήδη βγει στο Instagram")
    ap.add_argument("--show-short", metavar="ID", help="Short εκπομπής από το branch shows → YouTube")
    ap.add_argument("--review-now", action="store_true", help="έλεγχος YouTube χωρίς αναμονή 30 λεπτών")
    ap.add_argument("--tiktok-repost", metavar="ID", help="ξαναστέλνει ένα βίντεο στα πρόχειρα του TikTok")
    ap.add_argument("--tiktok-backlog", action="store_true", help="ένα παλιό ρετρό στο TikTok, αν είναι η ώρα")
    args = ap.parse_args()

    cfg = load_cfg()
    state = load_state()
    if args.youtube_check:
        import publish
        print("Συνδεδεμένο κανάλι YouTube:", publish.youtube_channel())
        return
    if args.facebook_check:
        import publish
        print("Facebook:", publish.facebook_check())
        return
    if args.tiktok_backlog:
        tiktok_backlog(cfg, state, datetime.now(ZoneInfo(cfg["schedule"]["timezone"])))
        save_state(state)
        return
    if args.tiktok_repost:
        tiktok_repost(cfg, state, args.tiktok_repost)
        save_state(state)
        return
    if args.show_short:
        show_short(cfg, state, args.show_short)
        save_state(state)
        return
    if args.facebook_repost:
        facebook_repost(cfg, state, args.facebook_repost)
        save_state(state)
        return
    if args.youtube_repost:
        youtube_repost(cfg, state, args.youtube_repost)
        save_state(state)
        return
    if args.review or args.review_now:
        if args.review_now:
            cfg["publish"]["youtube_review_minutes"] = 0
        if review_youtube(cfg, state):
            save_state(state)
        return
    now = datetime.now(ZoneInfo(cfg["schedule"]["timezone"]))
    slot, sport = due_slot(cfg, state, now) if cfg.get("active") else (None, None)
    if args.force:
        slot, sport = slot or now.strftime("%Y-%m-%d %H:%M") + " (manual)", sport or args.sport

    if args.check:
        print(f"due={'true' if slot else 'false'}")
        if os.environ.get("GITHUB_OUTPUT"):
            with open(os.environ["GITHUB_OUTPUT"], "a") as f:
                f.write(f"due={'true' if slot else 'false'}\n")
        return
    if not slot:
        print(f"{now:%H:%M} — δεν είναι ώρα ανάρτησης (ή active: false).")
        return

    queue = [i for i in pending(state) if item_sport(i) == sport]
    if sport == "sansimera":  # μόνο αυτό που είναι για σήμερα
        queue = [i for i in queue if json.loads((QUEUE / f"{i}.json").read_text()).get("air_date") == now.strftime("%Y-%m-%d")]
        if not queue:
            sys.exit("Δεν υπάρχει «Σαν σήμερα» για σήμερα.")
    if not queue:
        notify_low_queue(0, sport)
        sys.exit(f"Η ουρά ({sport}) είναι άδεια — δεν υπάρχει έτοιμο βίντεο.")
    item_id = queue[0]
    meta = json.loads((QUEUE / f"{item_id}.json").read_text())
    video_url = public_url(item_id)
    print(f"[{slot}] {meta['source_title']} → {meta['youtube_title']}")

    import brand
    import publish
    entry = {"slot": slot, "source_id": item_id, "source_title": meta["source_title"],
             "title": meta["youtube_title"], "sport": sport, "ok": False}
    errors = []
    pub = cfg["publish"]
    if pub.get("youtube"):
        try:
            yt_id = publish.youtube_upload(
                fetch_video(item_id), youtube_title(meta, cfg), meta["full_description"],
                privacy="private", paid_promotion=paid(meta, cfg))
            entry.update(youtube=f"https://youtube.com/shorts/{yt_id}", yt_id=yt_id,
                         yt_uploaded=datetime.now(ZoneInfo("UTC")).isoformat(),
                         yt_state="pending" if pub.get("youtube_auto_public") else "private")
            print("YouTube (ιδιωτικό):", entry["youtube"])
        except Exception as e:  # συνεχίζουμε στο Instagram ακόμα κι αν αποτύχει το YouTube
            errors.append(f"YouTube: {e}")
    if pub.get("instagram"):
        try:
            ig_caption = f"{brand.title(cfg, meta['youtube_title'].replace(' #shorts', ''))}\n\n{meta['full_description']}"
            entry["instagram"] = publish.instagram_upload(video_url, ig_caption)
            print("Instagram:", entry["instagram"])
        except Exception as e:
            errors.append(f"Instagram: {e}")
    if pub.get("facebook"):
        try:
            fb_text = f"{brand.title(cfg, meta['youtube_title'].replace(' #shorts', ''))}\n\n{meta['full_description']}"
            entry["facebook"] = publish.facebook_reel_upload(video_url, fb_text)
            print("Facebook:", entry["facebook"])
        except Exception as e:
            errors.append(f"Facebook: {e}")

    if pub.get("tiktok") and os.environ.get("TIKTOK_PUSH_KEY") and sport == "football":
        try:
            tt_text = f"{brand.title(cfg, meta['youtube_title'].replace(' #shorts', ''))}\n\n{meta['full_description']} {pub.get('tiktok_hashtags', '')}".strip()
            entry["tiktok_caption"] = tt_text[:2200]   # για τη λίστα «TikTok πρόχειρα» στο panel (τα πρόχειρα δεν παίρνουν λεζάντα)
            entry["tiktok"] = publish.tiktok_upload(fetch_video(item_id), tt_text, pub.get("tiktok_mode", "inbox"))
            entry["tiktok_at"] = datetime.now(ZoneInfo("UTC")).isoformat()
            print(entry["tiktok"])
        except Exception as e:
            errors.append(f"TikTok: {e}")

    entry["ok"] = bool(entry.get("youtube") or entry.get("instagram") or entry.get("facebook"))
    entry["errors"] = errors
    if entry["ok"]:
        state["posted_ids"].append(item_id)
    state["log"].append(entry)
    save_state(state)
    notify_low_queue(len(queue) - (1 if entry["ok"] else 0), sport)
    if errors:
        print("\n".join(errors), file=sys.stderr)
        sys.exit(1)  # το GitHub στέλνει email όταν αποτυγχάνει κάτι


if __name__ == "__main__":
    main()
