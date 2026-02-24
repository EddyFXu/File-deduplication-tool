import os
import sys

def create_fallback_icon(icon_path, png_path):
    try:
        from PIL import Image
        data = (
            "iVBORw0KGgoAAAANSUhEUgAAACAAAAAgCAYAAABzenr0AAAACXBIWXMAAAsSAAALEgHS3X78AAAA"
            "GXRFWHRTb2Z0d2FyZQB3d3cuaW5rc2NhcGUub3Jnm+48GgAAAPhJREFUWIXtl+0NwjAMhd/TAZ0A"
            "nUA6gE6gE5gEJoFMoBNwBM2rtgxJ2yqfOjZcVqx+1u63MxL/kiOqS0Y3Ak4IsD/BTfpAxhU57Im8"
            "ALgDubQAJuAhndxwQvP+2H6JAXuAM8Bjbi+uFBLbUxq9wC3AJH6i+9xLN+t7yZQU1rPGdk7YHhgE"
            "uqg1Be9ziPZyCOqRqEn8o7bOAfwBps8K0LNrXk40mfgFYK2Tf5gCi6i95vTY2KVw6C8CViLXZtz2"
            "tC9uYz3e1aUWKu2KrypowGWXrWw2BE4APx9zu0+S9b0B+G+Q/QP0GwJv+j+hxqAAAAAElFTkSuQmCC"
        )
        import base64
        raw = base64.b64decode(data)
        from io import BytesIO
        buf = BytesIO(raw)
        img = Image.open(buf)
        img.save(png_path)
        img.save(icon_path, format="ICO", sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)])
        print(f"Generated fallback assets: {icon_path}, {png_path}")
        return True
    except Exception as e:
        print(f"Failed to generate fallback assets: {e}")
        import traceback
        traceback.print_exc()
        return False

if __name__ == "__main__":
    assets_dir = os.path.join(os.path.dirname(__file__), "assets")
    if not os.path.exists(assets_dir):
        os.makedirs(assets_dir)
    icon_path = os.path.join(assets_dir, "logo.ico")
    png_path = os.path.join(assets_dir, "logo.png")
    if os.path.exists(icon_path) and os.path.exists(png_path):
        sys.exit(0)
    create_fallback_icon(icon_path, png_path)
