#!/usr/bin/env python3
"""Publie les APK déposés dans incoming/ : nouvelle release + catalogue apps.json.

Lancé par .github/workflows/publish.yml à chaque dépôt d'un .apk dans incoming/.
Pour chaque APK : lit package / versionCode / versionName dans le fichier lui-même,
vérifie la signature (même clé que toutes les apps du hub), refuse une version
déjà publiée ou plus ancienne, puis crée la release vN+1 avec le catalogue à jour.
Le journal des modifications vient de incoming/<nom>.txt s'il existe.

Test local sans rien publier :
  BUILD_TOOLS=/chemin/build-tools/34.0.0 python3 tools/publish.py --dry-run \
      --catalog apps.json --last-tag 5
"""
import argparse, glob, json, os, re, subprocess, sys, tempfile, time, urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPO = os.environ.get("GITHUB_REPOSITORY", "safinathan20032-crypto/apk-hub")
BASE = f"https://github.com/{REPO}/releases"


def run(*cmd, check=True):
    r = subprocess.run(cmd, capture_output=True, text=True)
    if check and r.returncode != 0:
        sys.exit(f"ÉCHEC : {' '.join(cmd)}\n{r.stdout}{r.stderr}")
    return r.stdout


def build_tools():
    bt = os.environ.get("BUILD_TOOLS")
    if bt:
        return bt
    home = os.environ.get("ANDROID_HOME") or os.environ.get("ANDROID_SDK_ROOT")
    if not home:
        sys.exit("ÉCHEC : ANDROID_HOME ou BUILD_TOOLS manquant")
    dirs = sorted(glob.glob(os.path.join(home, "build-tools", "*")),
                  key=lambda d: [int(x) for x in re.findall(r"\d+", os.path.basename(d))])
    if not dirs:
        sys.exit("ÉCHEC : aucun build-tools Android trouvé")
    return dirs[-1]


def inspect(apk, bt):
    """Renvoie (infos, erreur)."""
    r = subprocess.run([os.path.join(bt, "aapt2"), "dump", "badging", apk],
                       capture_output=True, text=True)
    m = re.search(r"^package: name='([^']+)' versionCode='(\d+)' versionName='([^']*)'",
                  r.stdout, re.M)
    if not m:
        return None, "fichier illisible (pas un APK valide)"
    label = (re.search(r"^application-label-fr:'([^']*)'", r.stdout, re.M)
             or re.search(r"^application-label:'([^']*)'", r.stdout, re.M))
    s = subprocess.run([os.path.join(bt, "apksigner"), "verify", "--print-certs", apk],
                       capture_output=True, text=True)
    certs = re.findall(r"certificate SHA-256 digest: ([0-9a-f]{64})", s.stdout)
    if s.returncode != 0 or not certs:
        return None, "signature invalide ou absente"
    return {"package": m.group(1), "versionCode": int(m.group(2)),
            "versionName": m.group(3), "label": label.group(1) if label else m.group(1),
            "certs": certs}, None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--catalog", help="apps.json local (sinon : celui de la dernière release)")
    ap.add_argument("--last-tag", type=int, help="numéro de la dernière release (sinon : lu sur GitHub)")
    a = ap.parse_args()

    os.chdir(ROOT)
    apks = sorted(glob.glob("incoming/*.apk"))
    if not apks:
        print("Rien à publier : aucun APK dans incoming/")
        return 0
    bt = build_tools()
    ref = open("tools/signing-cert.sha256").read().strip()
    tmp = tempfile.mkdtemp()

    if a.catalog:
        catalog = json.load(open(a.catalog, encoding="utf-8"))
    else:
        run("gh", "release", "download", "-R", REPO, "-p", "apps.json", "-D", tmp)
        catalog = json.load(open(os.path.join(tmp, "apps.json"), encoding="utf-8"))
    by_pkg = {x["package"]: x for x in catalog["apps"]}

    if a.last_tag is not None:
        last = a.last_tag
    else:
        tags = json.loads(run("gh", "api", f"repos/{REPO}/releases?per_page=100"))
        nums = [int(t["tag_name"][1:]) for t in tags if re.fullmatch(r"v\d+", t["tag_name"])]
        last = max(nums) if nums else 0
    tag = f"v{last + 1}"

    accepted, rejected, used_names = [], [], set()
    for apk in apks:
        info, err = inspect(apk, bt)
        name = os.path.basename(apk)
        if err:
            rejected.append(f"{name} : {err}")
            continue
        if ref not in info["certs"]:
            rejected.append(f"{name} : signé avec une autre clé que celle du hub "
                            f"(le téléphone refuserait la mise à jour)")
            continue
        old = by_pkg.get(info["package"])
        if old and info["versionCode"] <= old["versionCode"]:
            rejected.append(f"{name} : version {info['versionName']} (code {info['versionCode']}) "
                            f"déjà publiée ou plus ancienne que {old['versionName']} "
                            f"(code {old['versionCode']})")
            continue
        if any(x[1]["package"] == info["package"] for x in accepted):
            rejected.append(f"{name} : deux APK de la même app dans le même dépôt")
            continue
        asset = (os.path.basename(old["apkUrl"]) if old
                 else (re.sub(r"[^A-Za-z0-9]", "", info["label"]) or "App") + ".apk")
        if asset in used_names or asset == "apps.json":
            asset = info["package"].replace(".", "_") + ".apk"
        used_names.add(asset)
        note = os.path.splitext(apk)[0] + ".txt"
        changelog = (open(note, encoding="utf-8").read().strip() if os.path.exists(note)
                     else f"Version {info['versionName']}.")
        entry = {"name": old["name"] if old else info["label"],
                 "package": info["package"], "versionCode": info["versionCode"],
                 "versionName": info["versionName"],
                 "apkUrl": f"{BASE}/download/{tag}/{asset}", "changelog": changelog}
        accepted.append((apk, entry, asset, "mise à jour" if old else "nouvelle app"))

    for r in rejected:
        print("REFUSÉ  ", r)
    for apk, e, asset, kind in accepted:
        print(f"ACCEPTÉ  {e['name']} {e['versionName']} (code {e['versionCode']}, {kind}) -> {tag}/{asset}")

    if accepted:
        for _, e, _, _ in accepted:
            if e["package"] in by_pkg:
                by_pkg[e["package"]].update(e)
            else:
                catalog["apps"].append(e)
        out = os.path.join(tmp, "out")
        os.makedirs(out, exist_ok=True)
        cat_path = os.path.join(out, "apps.json")
        with open(cat_path, "w", encoding="utf-8") as f:
            json.dump(catalog, f, ensure_ascii=False, indent=2)
            f.write("\n")
        json.load(open(cat_path, encoding="utf-8"))
        files = [cat_path]
        for apk, _, asset, _ in accepted:
            dst = os.path.join(out, asset)
            with open(apk, "rb") as s, open(dst, "wb") as d:
                d.write(s.read())
            files.append(dst)
        notes = "\n".join(f"- {e['name']} {e['versionName']} : {e['changelog']}"
                          for _, e, _, _ in accepted)
        if a.dry_run:
            print(f"\n[essai] release {tag} avec : {[os.path.basename(f) for f in files]}")
            print(notes)
            print(open(cat_path, encoding="utf-8").read())
        else:
            # Brouillon d'abord : la release ne devient « latest » qu'une fois complète,
            # sinon Mon Store ne trouverait plus apps.json.
            run("gh", "release", "create", tag, "-R", REPO, "--draft", "--title", tag,
                "--notes", notes, *files)
            got = json.loads(run("gh", "release", "view", tag, "-R", REPO, "--json", "assets"))
            names = {x["name"] for x in got["assets"]}
            want = {os.path.basename(f) for f in files}
            if names != want:
                sys.exit(f"ÉCHEC : fichiers de la release incomplets ({names} au lieu de {want}); "
                         f"brouillon {tag} laissé non publié")
            run("gh", "release", "edit", tag, "-R", REPO, "--draft=false", "--latest")
            ok = False
            for _ in range(10):
                try:
                    with urllib.request.urlopen(f"{BASE}/latest/download/apps.json", timeout=30) as r:
                        ok = json.load(r) == catalog
                except Exception:
                    ok = False
                if ok:
                    break
                time.sleep(6)
            if not ok:
                sys.exit(f"ÉCHEC : {tag} publiée mais le catalogue en ligne ne correspond pas")
            print(f"PUBLIÉ   {tag}")

    if not a.dry_run:
        # Vide incoming/ pour que rien ne soit republié.
        run("git", "config", "user.name", "github-actions[bot]")
        run("git", "config", "user.email", "41898282+github-actions[bot]@users.noreply.github.com")
        for f in glob.glob("incoming/*"):
            if os.path.basename(f) != ".gitkeep":
                run("git", "rm", "-q", "-f", f)
        msg = (f"Publié {tag} : " + ", ".join(f"{e['name']} {e['versionName']}" for _, e, _, _ in accepted)
               if accepted else "incoming vidé : rien de publiable")
        run("git", "commit", "-q", "-m", msg)
        run("git", "push", "-q")

    return 1 if rejected else 0


if __name__ == "__main__":
    sys.exit(main())
