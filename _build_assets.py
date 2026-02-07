import os
import sys

def create_fallback_icon(icon_path, png_path):
    try:
        from PIL import Image, ImageDraw
        img = Image.new('RGBA', (256, 256), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        # Blue circle background
        draw.ellipse((10, 10, 246, 246), fill='#2196F3', outline='#1976D2', width=10)
        # White "D" like shape
        draw.rectangle((70, 60, 110, 196), fill='white')
        # Draw arc for D
        bbox = (70, 60, 190, 196)
        draw.chord(bbox, -90, 90, fill='white', outline=None)
        # Inner blue to make it look like D hole? No, simple is better.
        # Just a white filled D shape constructed crudely
        
        # Overwrite with better D
        img_d = Image.new('RGBA', (256, 256), (0, 0, 0, 0))
        draw_d = ImageDraw.Draw(img_d)
        draw_d.ellipse((10, 10, 246, 246), fill='#2196F3')
        
        # Draw "FD" text if possible, or just shapes
        # Let's just do a folder icon
        # Folder body
        draw_d.rectangle((50, 80, 206, 200), fill='white')
        # Folder tab
        draw_d.rectangle((50, 60, 120, 80), fill='white')
        
        img.save(png_path)
        img.save(icon_path, format='ICO', sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)])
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
    
    create_fallback_icon(icon_path, png_path)
