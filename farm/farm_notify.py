"""Webhook notifications (Discord / Teams / generic) when a job completes or fails.

Opt-in: nothing is sent unless ~/.farm/webhook exists and contains one https URL.
(Job names and counts leave the university network, so the URL is never committed or defaulted.)
"""
import json, os, urllib.request
from urllib.parse import urlparse

DONE = {"Completed": "completed", "Failed": "failed"}


def detect_events(prev, jobs):
    """prev: {job_id: status} from the last poll. Returns events for jobs that just finished."""
    events = []
    for j in jobs:
        old, new = prev.get(j["id"]), j["status"]
        finished = j.get("rendering", 0) == 0 and j["done"] + j.get("failed", 0) >= j["total"]
        if new == "Failed" and not finished:      # a task failed but Deadline is still retrying / other tasks still run
            continue
        if old is not None and old != new and new in DONE and old not in DONE:
            events.append({"id": j["id"], "name": j["name"], "kind": DONE[new], "done": j["done"], "total": j["total"], "failed": j.get("failed", 0)})
    return events


def format_payload(event, url=""):
    icon = "✅" if event["kind"] == "completed" else "❌"
    text = f"{icon} Render job “{event['name']}” {event['kind']}: {event['done']}/{event['total']} tasks" + (f", {event['failed']} failed" if event["failed"] else "")
    host = urlparse(url).netloc.lower()
    if "discord" in host: return {"content": text}
    if "office" in host or "webhook" in host or "logic.azure" in host or "powerplatform" in host: return {"text": text}
    return {"content": text, "text": text}


def post(url, payload, allow_http=False, timeout=8):
    """Never raises. Returns True on a 2xx answer."""
    if not (url.startswith("https://") or (allow_http and url.startswith("http://"))):
        return False
    try:
        req = urllib.request.Request(url, data=json.dumps(payload).encode(), headers={"Content-Type": "application/json", "User-Agent": "farm-notify"}, method="POST")
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return 200 <= r.status < 300
    except Exception:  # noqa
        return False


class Notifier:
    def __init__(self, path=None, allow_http=False, sender=post):
        self.path = path or os.path.expanduser("~/.farm/webhook")
        self.allow_http, self.sender = allow_http, sender
        self.prev = None            # first poll only records state, so a restart never re-announces old jobs

    def url(self):
        try:
            return open(self.path).read().strip()
        except OSError:
            return ""

    def check(self, jobs):
        """Call after every poll. Returns the list of events it tried to send."""
        cur = {j["id"]: j["status"] for j in jobs}
        if self.prev is None:
            self.prev = cur
            return []
        events = detect_events(self.prev, jobs)
        self.prev = cur
        url = self.url()
        if url:
            for e in events:
                self.sender(url, format_payload(e, url), self.allow_http) if self.sender is post else self.sender(url, format_payload(e, url))
        return events
