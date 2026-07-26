import os
from mutagen.id3 import ID3, TALB, TPE1, TPE2, error
from mutagen.flac import FLAC
from mutagen.mp4 import MP4

# ========================
# CONFIGURATION
# ========================
music_folder = r"D:\Music"  # Path to your music library

# ========================
# UPDATE FUNCTIONS
# ========================
def update_mp3(file_path, artist_name, album_name):
    try:
        audio = ID3(file_path)
    except error:
        audio = ID3()

    # Only update artist and album
    audio["TALB"] = TALB(encoding=3, text=album_name)   # Album name
    audio["TPE2"] = TPE2(encoding=3, text=artist_name)  # Album artist
    audio["TPE1"] = TPE1(encoding=3, text=artist_name)  # Track artist

    audio.save()
    print(f"Updated MP3: {file_path}")

def update_flac(file_path, artist_name, album_name):
    audio = FLAC(file_path)

    # Only update artist and album
    audio["album"] = album_name
    audio["albumartist"] = artist_name
    audio["artist"] = artist_name

    audio.save()
    print(f"Updated FLAC: {file_path}")

def update_m4a(file_path, artist_name, album_name):
    audio = MP4(file_path)

    # Only update artist and album
    audio["\xa9alb"] = album_name
    audio["aART"] = artist_name
    audio["\xa9ART"] = artist_name

    audio.save()
    print(f"Updated M4A: {file_path}")

# ========================
# MAIN LOOP
# ========================
for root, dirs, files in os.walk(music_folder):
    path_parts = os.path.normpath(root).split(os.sep)
    if len(path_parts) < 3:
        continue  # Skip folders not deep enough to have Artist/Album

    artist_name = path_parts[-2]  # Second-level folder
    album_name = path_parts[-1]   # Third-level folder

    for file in files:
        file_path = os.path.join(root, file)
        if file.lower().endswith(".mp3"):
            update_mp3(file_path, artist_name, album_name)
        elif file.lower().endswith(".flac"):
            update_flac(file_path, artist_name, album_name)
        elif file.lower().endswith(".m4a"):
            update_m4a(file_path, artist_name, album_name)

print("All songs updated: artist and album fields set from folder structure!")