"""Read Make's descriptions of its Facebook Pages and Instagram video modules (read-only)."""

import json
import time

from engine.make import Make, MakeError


def get(make, path, n=3000):
    try:
        data = make.call("GET", path)
        print(f"GET {path}: {json.dumps(data)[:n]}")
        return data
    except MakeError as error:
        print(f"GET {path}: {str(error)[:150]}")
    finally:
        time.sleep(2)


def main():
    make = Make()
    for app in ("facebook-pages", "instagram-business"):
        info = get(make, f"/imt/apps/{app}", 2500)
        version = (info or {}).get("app", {}).get("version", 1)
        for module in (["UploadVideo"] if app == "facebook-pages" else ["CreateVideoPost", "CreateReelPost"]):
            for path in (f"/imt/apps/{app}/{version}/modules/{module}", f"/imt/apps/{app}/modules/{module}",
                         f"/imt/apps/{app}/{module}", f"/imt/modules/{app}:{module}"):
                if get(make, path, 4000):
                    break


if __name__ == "__main__":
    main()
