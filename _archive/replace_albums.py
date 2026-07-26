import os
import random
from PIL import Image, ImageDraw, ImageFont
from mutagen.id3 import ID3, APIC, error
from mutagen.mp3 import MP3
from io import BytesIO

# ---------------- CONFIG ----------------
MUSIC_FOLDER = r"D:\Music"
IMAGE_SIZE = 500
MAX_FONT_SIZE = 80
FONT_PATH = None  # Or path to neon-style font like "cour.ttf"
NEON_COLORS = [
    (255, 20, 147),  # pink
    (148, 0, 211),   # purple
    (0, 255, 0),     # green
    (0, 255, 255),   # cyan
    (255, 140, 0),   # orange
    (255, 255, 0),   # yellow
    (255, 0, 255),   # magenta
]

# ---------------- HELPERS ----------------
def extract_artist(filename):
    name = os.path.splitext(filename)[0]
    parts = name.split(" - ")
    if len(parts) >= 2:
        return parts[0].strip()
    return name.strip()

# ---------------- NEON SNOWFLAKE COVER ----------------
def generate_neon_snow_cover(name, color):
    """Generate neon snowflake cover with dynamic snowflakes"""
    img = Image.new("RGB", (IMAGE_SIZE, IMAGE_SIZE), (0, 0, 0))
    draw = ImageDraw.Draw(img)

    # Draw dynamic snowflakes with random size and opacity
    for _ in range(150):
        x = random.randint(0, IMAGE_SIZE)
        y = random.randint(0, IMAGE_SIZE)
        size = random.randint(10, 25)  # size of snowflake
        opacity = random.randint(100, 255)
        snow = Image.new("RGBA", (size, size), (0,0,0,0))
        snow_draw = ImageDraw.Draw(snow)
        snow_draw.text((0,0), "*", fill=(255,255,255,opacity))
        img.paste(snow, (x,y), snow)

    # Auto-scale font
    font_size = MAX_FONT_SIZE
    font_path = FONT_PATH or "arial.ttf"
    font = ImageFont.truetype(font_path, font_size)
    bbox = draw.textbbox((0,0), name, font=font)
    while bbox[2]-bbox[0] > IMAGE_SIZE*0.9 and font_size > 10:
        font_size -= 2
        font = ImageFont.truetype(font_path, font_size)
        bbox = draw.textbbox((0,0), name, font=font)

    x = IMAGE_SIZE // 2
    y = IMAGE_SIZE // 2
    w, h = bbox[2]-bbox[0], bbox[3]-bbox[1]

    # Glow effect: shadow
    shadow_color = tuple(max(0, c-100) for c in color)
    for offset in range(5,0,-1):
        draw.text((x - w//2 + offset, y - h//2 + offset), name, font=font, fill=shadow_color)

    # Main neon text
    draw.text((x - w//2, y - h//2), name, font=font, fill=color)

    return img

# ---------------- EMBED COVER ----------------
def embed_cover(mp3_file, cover_image):
    audio = MP3(mp3_file, ID3=ID3)
    try:
        audio.add_tags()
    except error:
        pass
    img_bytes = BytesIO()
    cover_image.save(img_bytes, format="JPEG")
    img_bytes.seek(0)
    audio.tags.delall("APIC")
    audio.tags.add(
        APIC(
            encoding=3,
            mime='image/jpeg',
            type=3,
            desc='Cover',
            data=img_bytes.read()
        )
    )
    audio.save()
    print(f"[EMBEDDED] {os.path.basename(mp3_file)}")

# ---------------- PROCESS MUSIC ----------------
def process_all_music(folder):
    artist_covers = {}
    artist_colors = {}

    for root, _, files in os.walk(folder):
        for file in files:
            if not file.lower().endswith(".mp3"):
                continue
            mp3_path = os.path.join(root, file)
            artist = extract_artist(file)

            # Assign a random neon color for the artist if not already
            if artist not in artist_colors:
                artist_colors[artist] = random.choice(NEON_COLORS)

            # Generate cover if not already
            if artist not in artist_covers:
                artist_covers[artist] = generate_neon_snow_cover(artist, artist_colors[artist])

            # Embed cover
            embed_cover(mp3_path, artist_covers[artist])

if __name__ == "__main__":
    process_all_music(MUSIC_FOLDER)
    print("✅ All songs now have neon snowflake covers with dynamic snowflakes and unique colors per artist!")