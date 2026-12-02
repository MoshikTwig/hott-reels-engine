"""Find Make's own module names and fields for posting videos (read-only, plus throwaway test scenarios
that are never switched on and are deleted right away)."""

import json

from engine.make import Make, MakeError, _walk, FACEBOOK_APP, INSTAGRAM_APP

import time

CANDIDATES = [f"{INSTAGRAM_APP}:{n}" for n in ("CreateReelPost", "CreatePostReel", "CreateReel", "CreateReelsPost",
                                               "CreatePostReels", "CreatePostVideo", "CreateVideoPost")]


def templates(make):
    seen = {}
    for app in (FACEBOOK_APP, INSTAGRAM_APP):
        for params in ({"usedApps[]": app}, {"usedApps": app}, {}):
            for page in range(3):
                try:
                    found = make.call("GET", "/templates", params={"public": "true", "pg[limit]": 50,
                                                                   "pg[offset]": page * 50, **params})["templates"]
                except MakeError as error:
                    print(f"templates {params}: {str(error)[:200]}")
                    break
                print(f"templates {params} page {page}: {len(found)}")
                for t in found:
                    apps = json.dumps(t.get("usedApps", ""))
                    if app not in apps:
                        continue
                    pid = t.get("approvedId") or t.get("publishedId")
                    try:
                        bp = make.call("GET", f"/templates/{t['id']}/blueprint",
                                       params={"templatePublicId": pid, "forUse": "true"})["blueprint"]
                    except MakeError:
                        continue
                    for m in _walk(bp.get("flow", [])):
                        name = m.get("module", "")
                        if name.split(":")[0] in (FACEBOOK_APP, INSTAGRAM_APP) and name not in seen:
                            seen[name] = (m.get("version"), sorted((m.get("mapper") or {}).keys()))
                if not found or params == {}:
                    break
            if seen:
                break
    for name, (version, keys) in sorted(seen.items()):
        print(f"MODULE {name} v{version}: {keys}")


def probe(make, team, conn):
    for name in CANDIDATES:
        for version in (1, 2, 3, 4):
            time.sleep(4)
            bp = {"name": "HOTT probe (delete me)", "flow": [{"id": 1, "module": name, "version": version,
                  "parameters": {"__IMTCONN__": conn}, "mapper": {}, "metadata": {"designer": {"x": 0, "y": 0}}}],
                  "metadata": {"version": 1, "scenario": {"roundtrips": 1, "maxErrors": 3, "autoCommit": True}}}
            try:
                sc = make.call("POST", "/scenarios", params={"confirmed": "true"}, json={
                    "blueprint": json.dumps(bp), "scheduling": json.dumps({"type": "on-demand"}), "teamId": team})["scenario"]
            except MakeError as error:
                print(f"PROBE {name} v{version}: rejected {str(error)[:160]}")
                continue
            print(f"PROBE {name} v{version}: accepted, isinvalid={sc.get('isinvalid')} keys={sorted(sc.keys())[:30]}")
            try:
                iface = make.call("GET", f"/scenarios/{sc['id']}/interface")
                print(f"   interface: {json.dumps(iface)[:300]}")
            except MakeError as error:
                print(f"   interface: {str(error)[:120]}")
            make.call("DELETE", f"/scenarios/{sc['id']}", params={"confirmed": "true"})
            if not sc.get("isinvalid"):
                break


def main():
    make = Make()
    team = make.team_id()
    for path in ("/apps/facebook-pages", "/imt/apps/facebook-pages", "/apps/facebook-pages/modules",
                 "/sdk/apps/facebook-pages", "/apps"):
        try:
            print(f"GET {path}: {json.dumps(make.call('GET', path))[:400]}")
        except MakeError as error:
            print(f"GET {path}: {str(error)[:150]}")
        time.sleep(2)
    conns = sorted(c["id"] for c in make.connections(team) if c.get("accountName") == "facebook")
    probe(make, team, conns[0] if conns else None)


if __name__ == "__main__":
    main()
