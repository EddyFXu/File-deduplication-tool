import os
import sys

if __name__ == "__main__":
    dist_dir = os.path.join(os.path.dirname(__file__), "dist")
    src = os.path.join(dist_dir, "FileDedupTool.exe")
    dst = os.path.join(dist_dir, "文件去重小工具.exe")
    
    if os.path.exists(src):
        if os.path.exists(dst):
            os.remove(dst)
        os.rename(src, dst)
        print(f"Renamed to: {dst}")
    else:
        print(f"Source not found: {src}")
