import os
import shutil
from mutagen.easyid3 import EasyID3
import re

# ==== CONFIG ====
SOURCE_DIR = r"D:\Music\OrganizedMusic"          # Replace with your current music folder
DEST_DIR = r"C:\Music"   # Replace with your desired organized folder"

# ==== HELPER FUNCTIONS ====
def sanitize(text):
    """Remove invalid filesystem characters and strip spaces"""
    if not text:
        return "Unknown"
    invalid = '<>:"/\\|?*'
    for char in invalid:
        text = text.replace(char, '')
    return text.strip()

def normalize_artist(artist):
    """
    Normalizes artist names by removing everything after common collaboration delimiters:
    feat., .feat, ft., featuring, &, ,, X, x, with, w., +, Prod.
    Returns clean folder name.
    """
    artist = artist.lower().strip()

    # Split on all common delimiters
    delimiters = r'\s+feat\.|\.feat|\s+ft\.|\s+featuring|,|&| X | x | with | w\. | \+ | Prod\.'
    artist = re.split(delimiters, artist, flags=re.IGNORECASE)[0]

    artist = artist.strip()

    # Title-case with exceptions for small words
    def smart_title(s):
        words = s.split()
        small_words = {'da', 'the', 'with', 'and', 'of', 'a'}
        return ' '.join([w.capitalize() if w.lower() not in small_words else w.lower() for w in words])
    
    return sanitize(smart_title(artist))

def get_metadata(file_path):
    """Extract artist, album, title; skip songs with album=artist"""
    try:
        audio = EasyID3(file_path)
        artist_raw = audio.get("artist", ["Unknown Artist"])[0]
        album = audio.get("album", [None])[0]
        title = sanitize(audio.get("title", [os.path.splitext(os.path.basename(file_path))[0]])[0])

        # Skip songs where album = artist
        if not album or album.strip() == "" or album.lower() == artist_raw.lower():
            return None

        album = sanitize(album)
        artist = normalize_artist(artist_raw)
        return artist, album, title

    except Exception:
        return None

def move_file(src, dest):
    """Move file, adding (1), (2)... if duplicate exists"""
    base, ext = os.path.splitext(dest)
    counter = 1
    while os.path.exists(dest):
        dest = f"{base} ({counter}){ext}"
        counter += 1
    shutil.move(src, dest)

# ==== MAIN ORGANIZER ====
def organize_music():
    for root, _, files in os.walk(SOURCE_DIR):
        for file in files:
            if not file.lower().endswith(".mp3"):
                continue

            full_path = os.path.join(root, file)
            metadata = get_metadata(full_path)

            if not metadata:
                print(f"Skipping (album=artist or missing): {file}")
                continue

            artist, album, title = metadata
            album_path = os.path.join(DEST_DIR, artist, album)
            os.makedirs(album_path, exist_ok=True)

            new_file = os.path.join(album_path, f"{title}.mp3")

            try:
                move_file(full_path, new_file)
                print(f"Moved: {file} → {artist}/{album}")
            except Exception as e:
                print(f"Error moving {file}: {e}")

# ==== RUN SCRIPT ====
if __name__ == "__main__":
    organize_music()