import os
from mutagen.easyid3 import EasyID3
from mutagen.mp3 import MP3

# Toggle dry run
DRY_RUN = False

def extract_artist_from_filename(filename):
    """Extract the part before the first ' - ' in the filename"""
    name = os.path.splitext(filename)[0]  # remove .mp3
    if " - " in name:
        return name.split(" - ")[0].strip()
    return name  # fallback: use full name if no delimiter

def fix_album_tags(folder):
    fixed = 0
    skipped = 0

    for root, _, files in os.walk(folder):
        for file in files:
            if file.lower().endswith(".mp3"):
                path = os.path.join(root, file)

                # Load or create ID3 tags
                try:
                    audio = EasyID3(path)
                except Exception:
                    try:
                        audio = MP3(path)
                        audio.add_tags()
                        audio = EasyID3(path)
                    except Exception:
                        print(f"[ERROR] Couldn't read tags: {file}")
                        skipped += 1
                        continue

                # Extract album from filename
                album_name = extract_artist_from_filename(file)

                if DRY_RUN:
                    print(f"[DRY RUN] {file} -> Album = '{album_name}'")
                else:
                    audio["album"] = album_name
                    audio.save()
                    print(f"[FIXED] {file} -> Album = '{album_name}'")
                fixed += 1

    print("\n===== SUMMARY =====")
    print(f"Would Fix / Fixed: {fixed}")
    print(f"Skipped: {skipped}")


if __name__ == "__main__":
    folder_path = r"D:\Music"
    fix_album_tags(folder_path)