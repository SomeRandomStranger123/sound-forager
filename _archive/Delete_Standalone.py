import os
import shutil
from mutagen.easyid3 import EasyID3  # MP3
from mutagen.flac import FLAC          # FLAC

music_folder = r"D:\Music\OrganizedMusic"
trash_folder = r"D:\Music\Trash"

os.makedirs(trash_folder, exist_ok=True)

# Dictionary to track duplicates: {(artist, title, album): filepath}
track_map = {}

for root, dirs, files in os.walk(music_folder):
    for file in files:
        file_path = os.path.join(root, file)
        try:
            if file.lower().endswith(".mp3"):
                audio = EasyID3(file_path)
                artist = audio.get('artist', [''])[0]
                title = audio.get('title', [''])[0]
                album = audio.get('album', [''])[0]
            elif file.lower().endswith(".flac"):
                audio = FLAC(file_path)
                artist = audio.get('artist', [''])[0]
                title = audio.get('title', [''])[0]
                album = audio.get('album', [''])[0]
            else:
                continue

            # Normalize for comparison
            key = (artist.lower(), title.lower(), album.lower())

            # Check for [Standalone Recordings]
            if album.lower() == "[standalone recordings]":
                print(f"Moving to Trash (Standalone Recording): {file_path}")
                shutil.move(file_path, trash_folder)
                continue

            # Check for duplicates
            if key in track_map:
                print(f"Duplicate found, moving to Trash: {file_path}")
                shutil.move(file_path, trash_folder)
            else:
                track_map[key] = file_path

        except Exception as e:
            print(f"Error with {file_path}: {e}")

print("Cleanup completed. All moved files are in the Trash folder.")