import subprocess
from pathlib import Path

folder = Path(r"D:\Music\OrganizedMusic\Juice Wrld\OUTSIDERS")

for file in folder.glob("*.mp3"):
    temp = file.with_suffix(".tmp.mp3")

    subprocess.run([
        "ffmpeg",
        "-i", str(file),
        "-codec", "copy",
        "-metadata", "artist=Juice WRLD",
        "-metadata", "albumartist=Juice WRLD",
        "-metadata", "album=OUTSIDERS",
        "-metadata", "genre=Hip-Hop",
        "-y",
        str(temp)
    ], check=True)

    file.unlink()
    temp.rename(file)

print("Done!")