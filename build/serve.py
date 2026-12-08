#!/usr/bin/env python3
"""Постоянный опрос Telegram и публикация афиши с VPS."""

import subprocess
import sys
import time

import watch

ROOT = watch.HERE.parent
SITE = ROOT / "site"


def git(*args, cwd=None, check=True):
    return subprocess.run(
        ["git", "-c", "user.name=Афиша", "-c", "user.email=actions@github.com", *args],
        cwd=cwd or ROOT, check=check, timeout=60,
    )


def save():
    """Записывает состояние и выкладывает изменённую афишу одним push."""
    git("add", "-A", "--", "build/", "index.html", "robots.txt", "sitemap.xml")
    if git("diff", "--cached", "--quiet", check=False).returncode == 1:
        git("commit", "-m", "Состояние бота афиши")

    git("fetch", "--quiet", "origin")
    if git("rebase", "--quiet", "origin/source", check=False).returncode:
        git("rebase", "--abort", check=False)
        raise RuntimeError("Не удалось совместить состояние бота с веткой source")
    if git("diff", "--quiet", "origin/source", "HEAD", check=False).returncode == 0:
        return

    refs = ["HEAD:refs/heads/source"]
    if git("diff", "--quiet", "origin/source", "HEAD", "--", "build/tour.json", check=False).returncode == 1:
        # Это отдельный checkout с генерируемым HTML. После сбоя пересобираем
        # его от актуального main, чтобы сохранить чужие изменения ветки source.
        git("switch", "--quiet", "--detach", "--discard-changes", "origin/main", cwd=SITE)
        for script, args in (("site.py", ["build"]), ("deploy.py", [])):
            subprocess.run([sys.executable, str(watch.HERE / script), *args],
                           cwd=ROOT, check=True, timeout=60)
        git("add", "--", "index.html", "robots.txt", "sitemap.xml")
        if git("diff", "--cached", "--quiet", check=False).returncode == 1:
            git("commit", "--amend", "--no-edit")
        git("add", "-A", cwd=SITE)
        if git("diff", "--cached", "--quiet", cwd=SITE, check=False).returncode == 1:
            git("commit", "-m", "Обновить афишу по подтверждению в Telegram", cwd=SITE)
            sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=SITE, text=True).strip()
            refs.append(f"{sha}:refs/heads/main")

    git("push", "--atomic", "origin", *refs)


def main():
    bot = watch.tg("getMe")
    print(f"Бот @{bot['username']} подключён к Telegram")
    source_refresh = 0
    ready = False
    while True:
        try:
            if time.monotonic() >= source_refresh:
                save()
                if watch.ask():
                    save()
                source_refresh = time.monotonic() + 60
            watch.once(wait=25, persist=save)
            if not ready:
                print("Первый длинный опрос Telegram завершился успешно")
                ready = True
        except (SystemExit, OSError, subprocess.SubprocessError, RuntimeError) as error:
            print(f"Сбой опроса или публикации: {error}", file=sys.stderr)
            source_refresh = 0
            time.sleep(5)


if __name__ == "__main__":
    main()
