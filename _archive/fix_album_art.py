import os
from mutagen.id3 import ID3, APIC, error
from mutagen.flac import FLAC, Picture
from mutagen.mp4 import MP4, MP4Cover

# ========================
# CONFIGURATION
# ========================
music_folder = r"D:\Music\OrganizedMusic"  # Path to your music library

# ========================
# FUNCTIONS
# ========================

def get_first_cover(file_path):
    ext = os.path.splitext(file_path)[1].lower()
    
    if ext == ".mp3":
        try:
            audio = ID3(file_path)
        except error.ID3NoHeaderError:
            return None
        for tag in audio.values():
            if isinstance(tag, APIC):
                return tag.data
    elif ext == ".flac":
        audio = FLAC(file_path)
        if audio.pictures:
            return audio.pictures[0].data
    elif ext in [".m4a", ".mp4"]:
        audio = MP4(file_path)
        if "covr" in audio:
            return audio["covr"][0]
    return None

def apply_cover(file_path, cover_data):
    ext = os.path.splitext(file_path)[1].lower()
    
    if not cover_data:
        return
    
    if ext == ".mp3":
        try:
            audio = ID3(file_path)
        except error.ID3NoHeaderError:
            audio = ID3()
        audio.delall("APIC")
        audio.add(APIC(
            encoding=3,
            mime='image/jpeg',
            type=3,
            desc='Cover',
            data=cover_data
        ))
        audio.save(file_path)
    elif ext == ".flac":
        audio = FLAC(file_path)
        audio.clear_pictures()
        pic = Picture()
        pic.data = cover_data
        pic.type = 3
        pic.mime = "image/jpeg"
        audio.add_picture(pic)
        audio.save()
    elif ext in [".m4a", ".mp4"]:
        audio = MP4(file_path)
        audio["covr"] = [MP4Cover(cover_data, imageformat=MP4Cover.FORMAT_JPEG)]
        audio.save()

# ========================
# MAIN
# ========================

for artist_name in os.listdir(music_folder):
    artist_path = os.path.join(music_folder, artist_name)
    if not os.path.isdir(artist_path):
        continue
    
    for album_name in os.listdir(artist_path):
        album_path = os.path.join(artist_path, album_name)
        if not os.path.isdir(album_path):
            continue
        
        # Get all audio files in this album folder
        audio_files = [os.path.join(album_path, f) for f in os.listdir(album_path)
                       if f.lower().endswith((".mp3", ".flac", ".m4a", ".mp4"))]
        
        if not audio_files:
            continue
        
        # Take the first song's cover
        cover = get_first_cover(audio_files[0])
        if not cover:
            print(f"No cover found in album: {artist_name} - {album_name}")
            continue
        
        # Apply cover to all songs in album
        for file in audio_files:
            apply_cover(file, cover)
        print(f"Applied cover from '{os.path.basename(audio_files[0])}' to album: {artist_name} - {album_name}")