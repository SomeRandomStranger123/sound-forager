import os
import shutil

TARGET_DIR = r"D:\Music\OrganizedMusic"

def get_unique_path(path):
    base, ext = os.path.splitext(path)
    counter = 1

    while os.path.exists(path):
        path = f"{base} ({counter}){ext}"
        counter += 1

    return path

def organize_files(directory):
    for filename in os.listdir(directory):
        file_path = os.path.join(directory, filename)

        # Skip directories
        if os.path.isdir(file_path):
            continue

        # Skip files without dash
        if "-" not in filename:
            print(f"Skipping (no dash): {filename}")
            continue

        # Get folder name
        folder_name = filename.split("-")[0].strip()
        folder_path = os.path.join(directory, folder_name)

        # Create folder
        os.makedirs(folder_path, exist_ok=True)

        # Build destination path
        new_path = os.path.join(folder_path, filename)

        # 🔥 Handle duplicates here
        new_path = get_unique_path(new_path)

        try:
            shutil.move(file_path, new_path)
            print(f"Moved: {filename} -> {folder_name}/")
        except Exception as e:
            print(f"Error moving {filename}: {e}")

if __name__ == "__main__":
    organize_files(TARGET_DIR)