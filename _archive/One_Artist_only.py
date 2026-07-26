import os
import re
from mutagen.easyid3 import EasyID3
from mutagen.mp3 import MP3

MUSIC_FOLDER = r"D:\Music\OrganizedMusic"

# Split patterns (same as before)
SEPARATORS = [
    r" feat\.?", r" ft\.?", r" featuring",
    r",", r"&", r"\+", r" x ", r" X ",
    r" with ", r" w/ ", r" and ",
    r" prod\.?", r"\(feat.*?\)"
]

SPLIT_REGEX = re.compile("|".join(SEPARATORS), re.IGNORECASE)

# Things to remove entirely
JUNK_PATTERNS = [
    r"- topic", r"official", r"vevo"
]

JUNK_REGEX = re.compile("|".join(JUNK_PATTERNS), re.IGNORECASE)

# Custom capitalization overrides
CUSTOM_ARTISTS = {
    "juice wrld": "Juice WRLD",
    "xxxtentacion": "XXXTENTACION",
    "mgk": "Machine Gun Kelly",
    "a boogie wit da hoodie": "A Boogie Wit Da Hoodie"
}


def normalize_artist(name):
    if not name:
        return name

    name = name.strip()

    # Remove junk
    name = JUNK_REGEX.sub("", name)

    # Normalize spacing
    name = re.sub(r"\s+", " ", name).strip()

    # Lower for matching
    lower_name = name.lower()

    # Custom override first
    if lower_name in CUSTOM_ARTISTS:
        return CUSTOM_ARTISTS[lower_name]

    # Default: Title Case
    return name.title()


def get_main_artist(artist):
    parts = SPLIT_REGEX.split(artist)
    return parts[0].strip()


def process_file(file_path):
    try:
        audio = MP3(file_path, ID3=EasyID3)

        if "artist" not in audio:
            return

        original_artist = audio["artist"][0]

        main_artist = get_main_artist(original_artist)
        cleaned_artist = normalize_artist(main_artist)

        if original_artist != cleaned_artist:
            print(f"Fixing: {original_artist} -> {cleaned_artist}")

            audio["artist"] = cleaned_artist
            audio["albumartist"] = cleaned_artist

            audio.save()

    except Exception as e:
        print(f"Error: {file_path} -> {e}")


def walk_music(folder):
    for root, _, files in os.walk(folder):
        for file in files:
            if file.lower().endswith(".mp3"):
                process_file(os.path.join(root, file))


if __name__ == "__main__":
    walk_music(MUSIC_FOLDER)