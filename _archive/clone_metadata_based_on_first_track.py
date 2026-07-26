import os
from mutagen.id3 import ID3, APIC, TALB, TPE2, TDRC, TCON, error
from mutagen.flac import FLAC, Picture
from mutagen.mp4 import MP4, MP4Cover

music_folder = r"D:\Music\OrganizedMusic"

# 🔥 TAGS TO REMOVE (main cause of duplicates)
BAD_TAGS_MP3 = [
    "TRCK", "TPOS", "TCMP",
    "TXXX:MusicBrainz Album Id",
    "TXXX:MusicBrainz Release Group Id",
    "TXXX:MusicBrainz Track Id",
    "TXXX:MusicBrainz Artist Id",
    "TXXX:MusicBrainz Album Artist Id",
    "TXXX:MusicBrainz Release Status",
    "TXXX:MusicBrainz Release Type",
    "TXXX:MusicBrainz Release Country",
    "TXXX:MusicBrainz Disc Id",
    "TSOA", "TSOP", "TSO2"
]

BAD_TAGS_FLAC = [
    "tracknumber", "discnumber", "compilation",
    "musicbrainz_albumid", "musicbrainz_releasegroupid",
    "musicbrainz_trackid", "musicbrainz_artistid",
    "musicbrainz_albumartistid",
    "releasetype", "releasestatus", "releasecountry"
]

BAD_TAGS_MP4 = [
    "trkn", "disk", "cpil",
    "----:com.apple.iTunes:MusicBrainz Album Id",
    "----:com.apple.iTunes:MusicBrainz Release Group Id",
    "----:com.apple.iTunes:MusicBrainz Track Id"
]


def extract_metadata(file_path):
    ext = os.path.splitext(file_path)[1].lower()
    data = {}

    if ext == ".mp3":
        audio = ID3(file_path)
        data["album"] = audio.get("TALB")
        data["album_artist"] = audio.get("TPE2")
        data["year"] = audio.get("TDRC")
        data["genre"] = audio.get("TCON")

        for tag in audio.values():
            if isinstance(tag, APIC):
                data["cover"] = tag.data
                break

    elif ext == ".flac":
        audio = FLAC(file_path)
        data["album"] = audio.get("album", [None])[0]
        data["album_artist"] = audio.get("albumartist", [None])[0]
        data["year"] = audio.get("date", [None])[0]
        data["genre"] = audio.get("genre", [None])[0]
        data["cover"] = audio.pictures[0].data if audio.pictures else None

    elif ext in [".m4a", ".mp4"]:
        audio = MP4(file_path)
        data["album"] = audio.get("\xa9alb", [None])[0]
        data["album_artist"] = audio.get("aART", [None])[0]
        data["year"] = audio.get("\xa9day", [None])[0]
        data["genre"] = audio.get("\xa9gen", [None])[0]
        data["cover"] = audio["covr"][0] if "covr" in audio else None

    return data


def clean_and_apply(file_path, meta):
    ext = os.path.splitext(file_path)[1].lower()

    if ext == ".mp3":
        try:
            audio = ID3(file_path)
        except error.ID3NoHeaderError:
            audio = ID3()

        # 🔥 REMOVE BAD TAGS
        for tag in BAD_TAGS_MP3:
            audio.delall(tag)

        # Apply clean album metadata
        if meta["album"]:
            audio.setall("TALB", [meta["album"]])
        if meta["album_artist"]:
            audio.setall("TPE2", [meta["album_artist"]])
        if meta["year"]:
            audio.setall("TDRC", [meta["year"]])
        if meta["genre"]:
            audio.setall("TCON", [meta["genre"]])

        # Cover
        if meta["cover"]:
            audio.delall("APIC")
            audio.add(APIC(
                encoding=3,
                mime='image/jpeg',
                type=3,
                desc='Cover',
                data=meta["cover"]
            ))

        audio.save(file_path)

    elif ext == ".flac":
        audio = FLAC(file_path)

        for tag in BAD_TAGS_FLAC:
            if tag in audio:
                del audio[tag]

        if meta["album"]:
            audio["album"] = meta["album"]
        if meta["album_artist"]:
            audio["albumartist"] = meta["album_artist"]
        if meta["year"]:
            audio["date"] = meta["year"]
        if meta["genre"]:
            audio["genre"] = meta["genre"]

        if meta["cover"]:
            audio.clear_pictures()
            pic = Picture()
            pic.data = meta["cover"]
            pic.type = 3
            pic.mime = "image/jpeg"
            audio.add_picture(pic)

        audio.save()

    elif ext in [".m4a", ".mp4"]:
        audio = MP4(file_path)

        for tag in BAD_TAGS_MP4:
            if tag in audio:
                del audio[tag]

        if meta["album"]:
            audio["\xa9alb"] = [meta["album"]]
        if meta["album_artist"]:
            audio["aART"] = [meta["album_artist"]]
        if meta["year"]:
            audio["\xa9day"] = [meta["year"]]
        if meta["genre"]:
            audio["\xa9gen"] = [meta["genre"]]

        if meta["cover"]:
            audio["covr"] = [MP4Cover(meta["cover"], imageformat=MP4Cover.FORMAT_JPEG)]

        audio.save()


# ========================
# MAIN
# ========================

for artist in os.listdir(music_folder):
    artist_path = os.path.join(music_folder, artist)
    if not os.path.isdir(artist_path):
        continue

    for album in os.listdir(artist_path):
        album_path = os.path.join(artist_path, album)
        if not os.path.isdir(album_path):
            continue

        audio_files = [os.path.join(album_path, f) for f in os.listdir(album_path)
                       if f.lower().endswith((".mp3", ".flac", ".m4a", ".mp4"))]

        if not audio_files:
            continue

        meta = extract_metadata(audio_files[0])

        for file in audio_files:
            clean_and_apply(file, meta)

        print(f"🔥 Fully cleaned: {artist} - {album}")