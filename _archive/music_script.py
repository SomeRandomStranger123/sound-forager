import os
import re
import tkinter as tk
import difflib
from tkinter import filedialog, messagebox, scrolledtext
from mutagen.easyid3 import EasyID3
from mutagen.id3 import ID3, ID3NoHeaderError, APIC


# -------- CLEANING FUNCTION -------- #
def clean_filename(name):
    """
    Remove junk words, brackets, trailing numbers, extra spaces
    """
    junk_words = ["official", "video", "lyrics", "audio", "hd", "hq"]
    for word in junk_words:
        name = re.sub(rf"\b{word}\b", "", name, flags=re.IGNORECASE)

    # Remove content in brackets
    name = re.sub(r"\(.*?\)|\[.*?\]", "", name)

    # Remove trailing numbers
    name = re.sub(r"\b\d+\b$", "", name)

    # Normalize separators
    name = re.sub(r"[_]+", " ", name)
    name = re.sub(r"\s+", " ", name).strip()

    return name


def sanitize_title(artist, title):

    """
    Remove repeated artist names or very similar variations from the start of the title.
    Handles typos, duplicates, and multiple separators.
    """
    title_clean = title.strip()
    artist_clean = artist.strip()

    # Split title by separators like - or :
    parts = re.split(r'\s*[-:]\s*', title_clean)

    # Remove any leading parts that are very similar to artist name
    new_parts = []
    for p in parts:
        ratio = difflib.SequenceMatcher(None, p.lower(), artist_clean.lower()).ratio()
        if ratio < 0.8:  # keep part if it's less than 80% similar
            new_parts.append(p)

    # Join remaining parts back
    cleaned_title = ' - '.join(new_parts).strip()
    return cleaned_title


# -------- TAG & FILE UPDATE FUNCTION -------- #
def update_tags():
    folder = folder_path.get()
    artist_input = artist_entry.get().strip()
    album = album_entry.get().strip()

    output_box.delete(1.0, tk.END)

    if not os.path.isdir(folder):
        messagebox.showerror("Error", "Invalid folder.")
        return

    if not artist_input or not album:
        messagebox.showerror("Error", "Please enter both artist and album.")
        return

    mp3_files = [f for f in os.listdir(folder) if f.lower().endswith(".mp3")]

    if not mp3_files:
        messagebox.showinfo("Info", "No MP3 files found in the folder.")
        return

    for file in mp3_files:
        old_path = os.path.join(folder, file)
        base = os.path.splitext(file)[0]

        try:
            # Clean filename and remove duplicate artist
            title = clean_filename(base)
            title = sanitize_title(artist_input, title)
            title = title.title()
            artist = artist_input.title()

            # -------- TAG HANDLING -------- #
            try:
                audio_easy = EasyID3(old_path)
            except ID3NoHeaderError:
                audio = ID3()
                audio.save(old_path)
                audio_easy = EasyID3(old_path)

            audio_easy["artist"] = artist
            audio_easy["album"] = album
            audio_easy["title"] = title
            audio_easy.save()

            # Remove all comments
            audio_id3 = ID3(old_path)
            audio_id3.delall("COMM")
            audio_id3.save()

            # -------- RENAME FILE TO Artist - Title -------- #
            new_filename = f"{artist} - {title}.mp3"
            new_path = os.path.join(folder, new_filename)

            # Prevent duplicates intelligently
            counter = 1
            while os.path.exists(new_path):
                new_filename = f"{artist} - {title} ({counter}).mp3"
                new_path = os.path.join(folder, new_filename)
                counter += 1

            os.rename(old_path, new_path)
            output_box.insert(tk.END, f"Renamed: {file} -> {new_filename}\n")

        except Exception as e:
            output_box.insert(tk.END, f"Error: {file} -> {e}\n")

    output_box.insert(tk.END, "\nDone!")


# -------- ALBUM COVER FUNCTION -------- #
def update_album_cover():
    folder = folder_path.get()
    if not os.path.isdir(folder):
        messagebox.showerror("Error", "Invalid folder.")
        return

    cover_path = filedialog.askopenfilename(
        title="Select Album Cover Image",
        filetypes=[("Image Files", "*.jpg *.jpeg *.png")]
    )

    if not cover_path:
        return

    mp3_files = [f for f in os.listdir(folder) if f.lower().endswith(".mp3")]

    for file in mp3_files:
        file_path = os.path.join(folder, file)
        try:
            try:
                audio = ID3(file_path)
            except ID3NoHeaderError:
                audio = ID3()
                audio.save(file_path)
                audio = ID3(file_path)

            # Remove existing album covers
            audio.delall("APIC")

            # Add new cover
            with open(cover_path, "rb") as img:
                audio.add(
                    APIC(
                        encoding=3,
                        mime="image/jpeg",
                        type=3,
                        desc="Cover",
                        data=img.read()
                    )
                )
            audio.save()
            output_box.insert(tk.END, f"Added cover to: {file}\n")

        except Exception as e:
            output_box.insert(tk.END, f"Error adding cover to {file}: {e}\n")

    output_box.insert(tk.END, "\nAlbum cover update complete!\n")


# -------- GUI -------- #
def browse_folder():
    folder_selected = filedialog.askdirectory()
    folder_path.set(folder_selected)


root = tk.Tk()
root.title("MP3 Cleaner, Tagger & Cover Tool")
root.geometry("600x500")

folder_path = tk.StringVar()

tk.Label(root, text="Folder:").pack(anchor="w", padx=10, pady=(10, 0))
tk.Entry(root, textvariable=folder_path, width=70).pack(padx=10)
tk.Button(root, text="Browse", command=browse_folder).pack(pady=5)

tk.Label(root, text="Default Artist:").pack(anchor="w", padx=10)
artist_entry = tk.Entry(root, width=70)
artist_entry.pack(padx=10, pady=5)

tk.Label(root, text="Album:").pack(anchor="w", padx=10)
album_entry = tk.Entry(root, width=70)
album_entry.pack(padx=10, pady=5)

tk.Button(root, text="Clean & Update Tags", command=update_tags).pack(pady=5)
tk.Button(root, text="Add/Update Album Cover", command=update_album_cover).pack(pady=5)

output_box = scrolledtext.ScrolledText(root, height=15)
output_box.pack(padx=10, pady=10, fill=tk.BOTH, expand=True)

root.mainloop()