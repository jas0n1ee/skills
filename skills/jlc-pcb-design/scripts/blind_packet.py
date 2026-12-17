"""Stage a clean-context PCB question. The teacher checks content before sharing."""
import argparse
import hashlib
from pathlib import Path
import shutil
import tempfile


def digest(folder):
    result = hashlib.sha256()
    for item in sorted(folder.rglob("*")):
        if item.is_file():
            result.update(item.relative_to(folder).as_posix().encode("utf-8") + b"\0")
            result.update(hashlib.sha256(item.read_bytes()).digest())
    return result.hexdigest()


def stage(tmp, facts, images):
    root = Path(__file__).resolve().parents[1]
    if tmp.resolve().is_relative_to(root):
        raise ValueError("Keep temporary questions outside the skill.")
    for path in [facts, *images]:
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"Expected a regular file: {path}")
    if facts.suffix.lower() not in (".txt", ".json", ".md"):
        raise ValueError("Use a neutral UTF-8 text or JSON question.")
    if not facts.read_text(encoding="utf-8-sig").strip():
        raise ValueError("Empty question.")
    if any(p.suffix.lower() not in (".png", ".jpg", ".jpeg", ".webp") for p in images):
        raise ValueError("Use PNG, JPEG or WebP figures.")
    tmp.mkdir(parents=True, exist_ok=True)
    packet = Path(tempfile.mkdtemp(prefix="pcb-", dir=tmp.resolve()))
    try:
        case, guide = packet / "case", packet / "guide"
        case.mkdir()
        guide.mkdir()
        shutil.copyfile(facts, case / ("facts" + facts.suffix.lower()))
        for i, path in enumerate(images, 1):
            shutil.copyfile(path, case / f"fig{i}{path.suffix.lower()}")
        # Exclude project links, history, teacher notes and cached files.
        for rel in ("SKILL.md", "references", "scripts", "agents"):
            path = root / rel
            if path.is_symlink():
                raise ValueError(f"Unexpected link: {rel}")
            if path.is_dir():
                (guide / rel).mkdir()
                for src in path.iterdir():
                    if src.is_file() and not src.is_symlink() and not src.name.startswith("."):
                        shutil.copyfile(src, guide / rel / src.name)
            else:
                shutil.copyfile(path, guide / rel)
        return packet, digest(case), digest(guide)
    except BaseException:
        shutil.rmtree(packet)
        raise


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tmp", required=True, type=Path)
    parser.add_argument("facts", type=Path)
    parser.add_argument("images", nargs="*", type=Path)
    args = parser.parse_args()
    packet, question, version = stage(args.tmp, args.facts, args.images)
    print(f"case={question} guide={version}")
    print(f"只读 {packet} 内的 case 题面和 guide/SKILL.md，自选必要的 guide 参考。"
          "有图请实际看图。不得访问其他目录、历史、网络或 EDA，不写文件、不再委派。"
          "审查这处设计，给出最值得保留或调整的一点。可以判定无问题或证据不足。"
          "180 字内写明位置、依据、影响边界、如何复核和采用的小节。")
