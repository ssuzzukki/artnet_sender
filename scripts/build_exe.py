from pathlib import Path
import subprocess
import sys


ROOT_DIR = Path(__file__).resolve().parent.parent
SRC_DIR = ROOT_DIR / "src"
ENTRYPOINT = SRC_DIR / "artnet_sender" / "main.py"
DIST_DIR = ROOT_DIR / "dist"
BUILD_DIR = ROOT_DIR / "build"


def build_command():
    return [
        sys.executable,
        "-m",
        "PyInstaller",
        "--onefile",
        "--windowed",
        "--name",
        "artnet_sender",
        "--paths",
        str(SRC_DIR),
        "--distpath",
        str(DIST_DIR),
        "--workpath",
        str(BUILD_DIR / "pyinstaller"),
        "--specpath",
        str(BUILD_DIR),
        "--clean",
        "--noconfirm",
        str(ENTRYPOINT),
    ]


def main():
    cmd = build_command()
    print("Running:", " ".join(cmd))
    subprocess.run(cmd, cwd=ROOT_DIR, check=True)
    output_name = "artnet_sender.exe" if sys.platform.startswith("win") else "artnet_sender"
    output_path = DIST_DIR / output_name
    print(f"Built executable: {output_path}")


if __name__ == "__main__":
    main()
