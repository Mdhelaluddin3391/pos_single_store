import io
import os
import re
import logging
from PIL import Image, ImageOps
from django.core.files.uploadedfile import InMemoryUploadedFile
from django.core.files.storage import default_storage

logger = logging.getLogger(__name__)

def compress_image_bytes(image_source, quality=82, crop_to_square=False, crop_anchor='center', max_dimension=1000):
    """
    Core engine to process an image from file-like object, path, or bytes:
    1. EXIF orientation correction.
    2. Optional square crop (or fit pad).
    3. Resizing down to max_dimension (preserving aspect ratio).
    4. Color mode conversion (RGB or RGBA).
    5. WebP compression (target 35KB - 85KB).
    Returns (bytes_io, width, height).
    """
    if isinstance(image_source, (str, os.PathLike)):
        raw_img = Image.open(image_source)
    elif isinstance(image_source, bytes):
        raw_img = Image.open(io.BytesIO(image_source))
    else:
        if hasattr(image_source, 'seek'):
            image_source.seek(0)
        raw_img = Image.open(image_source)

    img = raw_img
    try:
        img.load()

        # Respect EXIF orientation so mobile camera photos are never upside-down or sideways
        try:
            transposed = ImageOps.exif_transpose(img)
            if transposed is not None and transposed is not img:
                img.close()
                img = transposed
        except Exception:
            pass

        # Square cropping or directional padding
        if crop_to_square:
            w, h = img.size
            anchor = (crop_anchor or 'center').lower().strip()

            if anchor in ('fit', 'contain', 'pad'):
                max_dim = max(w, h)
                has_alpha = img.mode in ('RGBA', 'LA') or (img.mode == 'P' and 'transparency' in img.info)
                bg_color = (255, 255, 255, 0) if has_alpha else (255, 255, 255)
                canvas_mode = 'RGBA' if has_alpha else 'RGB'
                square_canvas = Image.new(canvas_mode, (max_dim, max_dim), bg_color)
                offset_x = (max_dim - w) // 2
                offset_y = (max_dim - h) // 2
                if has_alpha:
                    alpha_img = img.convert('RGBA')
                    square_canvas.paste(alpha_img, (offset_x, offset_y), alpha_img)
                    alpha_img.close()
                else:
                    square_canvas.paste(img, (offset_x, offset_y))
                img.close()
                img = square_canvas
            elif w != h:
                min_dim = min(w, h)
                if w > h:
                    top = 0
                    if anchor == 'left':
                        left = 0
                    elif anchor == 'right':
                        left = w - min_dim
                    else:
                        left = (w - min_dim) // 2
                    cropped = img.crop((left, top, left + min_dim, top + min_dim))
                else:
                    left = 0
                    if anchor == 'top':
                        top = 0
                    elif anchor == 'bottom':
                        top = h - min_dim
                    else:
                        top = (h - min_dim) // 2
                    cropped = img.crop((left, top, left + min_dim, top + min_dim))
                img.close()
                img = cropped

        # Downscale large camera images (e.g. 12MP/48MP) to crisp max_dimension (default 1000px)
        if img.width > max_dimension or img.height > max_dimension:
            img.thumbnail((max_dimension, max_dimension), Image.Resampling.LANCZOS)

        # Convert color modes properly for WebP (handle CMYK, P, RGBA, RGB)
        if img.mode in ('RGBA', 'LA') or (img.mode == 'P' and 'transparency' in img.info):
            if img.mode != 'RGBA':
                converted = img.convert('RGBA')
                img.close()
                img = converted
        elif img.mode != 'RGB':
            converted = img.convert('RGB')
            img.close()
            img = converted

        out_w, out_h = img.width, img.height
        output = io.BytesIO()
        save_kwargs = {'format': 'WEBP', 'quality': quality}
        if img.mode == 'RGBA':
            save_kwargs['method'] = 6
        img.save(output, **save_kwargs)
        output.seek(0)
        return output, out_w, out_h
    finally:
        try:
            img.close()
        except Exception:
            pass
        if raw_img is not img:
            try:
                raw_img.close()
            except Exception:
                pass


def compress_to_webp(image_field, quality=82, crop_to_square=False, crop_anchor='center', target_filename=None, max_dimension=1000, upload_folder=''):
    """
    Takes an ImageField (or FileField containing an image),
    compresses it to WebP format, standardizes its filename (Option 2: Barcode / SKU),
    and replaces the file content before database save.
    Returns True if compression was applied, False otherwise.
    """
    if not image_field:
        return False
        
    if getattr(image_field, '_committed', False):
        # File is already saved on storage, don't re-compress on every save
        return False

    try:
        output, _, _ = compress_image_bytes(
            image_field, 
            quality=quality, 
            crop_to_square=crop_to_square, 
            crop_anchor=crop_anchor, 
            max_dimension=max_dimension
        )

        # Standardize target filename
        if target_filename:
            clean_base = re.sub(r'[^a-zA-Z0-9_\-\.]', '_', str(target_filename).strip())
            base_name = os.path.splitext(os.path.basename(clean_base))[0] or 'product'
        else:
            raw_name = getattr(image_field, 'name', '') or ''
            base_name = os.path.splitext(os.path.basename(raw_name))[0] or 'image'
            base_name = re.sub(r'[^a-zA-Z0-9_\-\.]', '_', base_name)

        filename = f"{base_name}.webp"

        # If upload_folder is given or deduce from image_field.field.upload_to
        folder = upload_folder or getattr(getattr(image_field, 'field', None), 'upload_to', '')
        if folder:
            rel_dest = os.path.join(str(folder).rstrip('/'), filename)
            # Remove old file if exact same filename exists so Django doesn't append random hash
            try:
                if default_storage.exists(rel_dest):
                    default_storage.delete(rel_dest)
            except Exception:
                pass

        # Replace ImageField with optimized WebP file
        image_field.file = InMemoryUploadedFile(
            output, 
            'ImageField', 
            filename, 
            'image/webp',
            output.getbuffer().nbytes,
            None
        )
        image_field.name = filename
        return True
    except Exception as e:
        logger.error(f"Failed to compress image to WebP: {e}")
        return False
