from mutagen.easyid3 import EasyID3
from mutagen.id3 import ID3, APIC
import os
import re
import logging

# -----------------------------
# CONFIG
# -----------------------------
music_folder = r"D:\Music"  # Your music folder
singles_album = "Singles"
single_cover_path = r"D:\Music\singles_cover.jpg"  # cover for all singles

# Logging
logging.basicConfig(
    filename="music_fix.log",
    filemode="w",
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s"
)

# -----------------------------
# HELPER FUNCTIONS
# -----------------------------
def get_album_base(name):
    base = name.lower()
    base = re.sub(r"\(\d+\)", "", base)
    return " ".join(base.split())

def clean_artist_name(artist):
    return re.split(r"&|X|\+|,", artist)[0].strip()

def set_cover(audio_path, cover_path):
    if not os.path.exists(cover_path):
        return
    audio = ID3(audio_path)
    for key in list(audio.keys()):
        if key.startswith("APIC"):
            del audio[key]
    with open(cover_path, 'rb') as img:
        audio.add(APIC(
            encoding=3,
            mime='image/jpeg',
            type=3,
            desc='Cover',
            data=img.read()
        ))
    audio.save()

def unify_album_cover(file_paths):
    if not file_paths:
        return
    first_audio = ID3(file_paths[0])
    cover_data = None
    mime_type = 'image/jpeg'
    for key in first_audio.keys():
        if key.startswith("APIC"):
            cover_data = first_audio[key].data
            mime_type = first_audio[key].mime
            break
    if not cover_data:
        return
    for path in file_paths:
        audio = ID3(path)
        for key in list(audio.keys()):
            if key.startswith("APIC"):
                del audio[key]
        audio.add(APIC(
            encoding=3,
            mime=mime_type,
            type=3,
            desc="Cover",
            data=cover_data
        ))
        audio.save()

# -----------------------------
# SCAN ALBUMS
# -----------------------------
album_map = {}
album_files = {}

for root, dirs, files in os.walk(music_folder):
    for file in files:
        if file.lower().endswith(".mp3"):
            path = os.path.join(root, file)
            audio = EasyID3(path)
            album_name = audio.get("album", [""])[0]
            title_name = audio.get("title", [""])[0]

            if album_name == "" or album_name.strip() == title_name.strip():
                continue

            base_album = get_album_base(album_name)
            if base_album not in album_map:
                album_map[base_album] = album_name
            canonical = album_map[base_album]

            if canonical not in album_files:
                album_files[canonical] = []
            album_files[canonical].append(path)

# -----------------------------
# PROCESS TRACKS
# -----------------------------
for root, dirs, files in os.walk(music_folder):
    for file in files:
        if file.lower().endswith(".mp3"):
            path = os.path.join(root, file)
            audio = EasyID3(path)
            album_name = audio.get("album", [""])[0]
            title_name = audio.get("title", [""])[0]
            artist_name = audio.get("artist", [""])[0]

            main_artist = clean_artist_name(artist_name)
            log_msg = f"File: {file} | Title: {title_name} | Artist before: {artist_name} | Album before: {album_name} "

            # -----------------------------
            # SINGLES
            # -----------------------------
            if album_name == "" or album_name.strip() == title_name.strip():
                audio["album"] = singles_album
                audio["artist"] = main_artist
                audio["albumartist"] = main_artist
                audio["compilation"] = "0"
                # Remove conflicting tags
                for t in ["albumsort", "date", "originaldate", "release date"]:
                    if t in audio:
                        del audio[t]
                audio.save()
                set_cover(path, single_cover_path)
                log_msg += f"=> Single detected | Album: {singles_album} | Artist: {main_artist} | Cover set"
            else:
                # -----------------------------
                # MERGED ALBUMS
                # -----------------------------
                base_album = get_album_base(album_name)
                canonical_album = album_map.get(base_album, album_name)
                audio["album"] = canonical_album
                audio["artist"] = main_artist
                audio["albumartist"] = main_artist
                audio["compilation"] = "0"
                # Remove conflicting tags
                for t in ["albumsort", "date", "originaldate", "release date"]:
                    if t in audio:
                        del audio[t]
                audio.save()
                log_msg += f"=> Album processed | Album: {canonical_album} | Artist: {main_artist}"

            logging.info(log_msg)
            print(log_msg)

# -----------------------------
# UNIFY ALL ALBUM COVERS
# -----------------------------
for album, files in album_files.items():
    unify_album_cover(files)
    logging.info(f"Unified cover for album: {album} ({len(files)} tracks)")