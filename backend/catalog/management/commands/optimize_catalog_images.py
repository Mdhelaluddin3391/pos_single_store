import os
import re
from django.core.management.base import BaseCommand
from django.conf import settings
from django.utils.text import slugify
from catalog.models import Product, Category, Banner
from catalog.image_utils import compress_image_bytes

class Command(BaseCommand):
    help = (
        "Batch converts and standardizes all existing catalog images (Products, Categories, Banners) "
        "into optimized WebP format with Option 2 naming ({barcode}.webp) and size target 35KB-85KB. "
        "Strictly touches ONLY image file references in database — no pricing, inventory, or order data is touched."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            '--dry-run',
            action='store_true',
            help='Simulate conversion and show proposed filenames and size savings without saving changes.',
        )
        parser.add_argument(
            '--cleanup-orphans',
            action='store_true',
            help='Delete old raw image files after all database references are migrated to the new webp files.',
        )

    def handle(self, *args, **options):
        dry_run = options.get('dry_run', False)
        cleanup_orphans = options.get('cleanup_orphans', False)
        media_root = settings.MEDIA_ROOT

        self.stdout.write(self.style.NOTICE("=" * 65))
        self.stdout.write(self.style.NOTICE(" ExiDash Image Optimization & Option 2 Standard Naming "))
        self.stdout.write(self.style.NOTICE(f" Mode: {'DRY RUN (Preview Only)' if dry_run else 'LIVE EXECUTION'}"))
        self.stdout.write(self.style.NOTICE("=" * 65))

        # 1. OPTIMIZE PRODUCTS
        products = Product.objects.exclude(image_primary='').exclude(image_primary__isnull=True).order_by('id')
        total_products = products.count()
        self.stdout.write(f"\nProcessing {total_products} products with primary images...")

        prod_success = 0
        prod_skipped = 0
        prod_errors = 0
        total_prod_bytes_before = 0
        total_prod_bytes_after = 0
        old_files_to_clean = set()

        for idx, p in enumerate(products, 1):
            rel_source = str(p.image_primary.name)
            abs_source = os.path.join(media_root, rel_source)

            if not os.path.exists(abs_source):
                self.stdout.write(self.style.WARNING(f"  [{idx}/{total_products}] Product #{p.id} ('{p.name[:25]}'): file missing at {rel_source}"))
                prod_skipped += 1
                continue

            try:
                size_before = os.path.getsize(abs_source)
                total_prod_bytes_before += size_before

                # Option 2 Naming: Barcode -> SKU -> prod_{id}
                clean_barcode = re.sub(r'[^a-zA-Z0-9_\-\.]', '', str(p.barcode or '').strip())
                clean_sku = re.sub(r'[^a-zA-Z0-9_\-\.]', '', str(p.sku or '').strip())

                target_stem = clean_barcode or clean_sku or f"prod_{p.id}"
                target_filename = f"{target_stem}.webp"
                target_rel = os.path.join('images', target_filename)
                target_abs = os.path.join(media_root, target_rel)

                if dry_run:
                    self.stdout.write(f"  [DRY-RUN] #{p.id} ({p.name[:20]}) {rel_source} -> {target_rel} ({size_before / 1024:.1f} KB)")
                    prod_success += 1
                    continue

                # Read source image bytes (safe even if source is shared across multiple variants)
                with open(abs_source, 'rb') as f:
                    source_bytes = f.read()

                crop_anchor = getattr(p, '_crop_anchor', 'center') or 'center'
                output_buf, width, height = compress_image_bytes(
                    source_bytes,
                    quality=82,
                    crop_to_square=True,
                    crop_anchor=crop_anchor,
                    max_dimension=1000
                )
                optimized_data = output_buf.getvalue()
                size_after = len(optimized_data)
                total_prod_bytes_after += size_after

                # Write to target path
                os.makedirs(os.path.dirname(target_abs), exist_ok=True)
                with open(target_abs, 'wb') as f:
                    f.write(optimized_data)

                # Keep track of old file if different from target for cleanup
                if os.path.normpath(abs_source) != os.path.normpath(target_abs):
                    old_files_to_clean.add(abs_source)

                # STRICT SAFETY: Update ONLY image_primary field via SQL update()
                Product.objects.filter(pk=p.pk).update(image_primary=target_rel)
                prod_success += 1

                if idx % 25 == 0 or idx == total_products:
                    self.stdout.write(f"  Progress: {idx}/{total_products} products processed... (Saved {p.name[:18]} as {target_filename} - {size_after / 1024:.1f} KB)")

            except Exception as e:
                self.stdout.write(self.style.ERROR(f"  [ERROR] Product #{p.id} ({p.name[:20]}): {e}"))
                prod_errors += 1

        self.stdout.write(self.style.SUCCESS(
            f"Product Optimization Complete! Success: {prod_success}, Skipped: {prod_skipped}, Errors: {prod_errors}"
        ))
        if not dry_run and total_prod_bytes_before > 0:
            saved_mb = (total_prod_bytes_before - total_prod_bytes_after) / (1024 * 1024)
            pct = ((total_prod_bytes_before - total_prod_bytes_after) / total_prod_bytes_before) * 100
            self.stdout.write(
                f"  Product Media Size: {total_prod_bytes_before / (1024*1024):.2f} MB -> "
                f"{total_prod_bytes_after / (1024*1024):.2f} MB (Saved {saved_mb:.2f} MB / {pct:.1f}%)"
            )

        # 2. OPTIMIZE CATEGORIES
        categories = Category.objects.exclude(image='').exclude(image__isnull=True).order_by('id')
        total_categories = categories.count()
        self.stdout.write(f"\nProcessing {total_categories} categories with images...")
        cat_success = 0

        for c in categories:
            rel_source = str(c.image.name)
            abs_source = os.path.join(media_root, rel_source)
            if not os.path.exists(abs_source):
                continue
            try:
                clean_slug = slugify(c.name) or f"cat_{c.id}"
                target_filename = f"{clean_slug}.webp"
                target_rel = os.path.join('categories', target_filename)
                target_abs = os.path.join(media_root, target_rel)

                if dry_run:
                    self.stdout.write(f"  [DRY-RUN] Cat #{c.id} ({c.name}) {rel_source} -> {target_rel}")
                    cat_success += 1
                    continue

                with open(abs_source, 'rb') as f:
                    source_bytes = f.read()

                output_buf, _, _ = compress_image_bytes(
                    source_bytes,
                    quality=82,
                    crop_to_square=(c.image_aspect_ratio == 'square'),
                    max_dimension=800
                )
                optimized_data = output_buf.getvalue()

                os.makedirs(os.path.dirname(target_abs), exist_ok=True)
                with open(target_abs, 'wb') as f:
                    f.write(optimized_data)

                if os.path.normpath(abs_source) != os.path.normpath(target_abs):
                    old_files_to_clean.add(abs_source)

                Category.objects.filter(pk=c.pk).update(image=target_rel)
                cat_success += 1
            except Exception as e:
                self.stdout.write(self.style.ERROR(f"  [ERROR] Category #{c.id}: {e}"))

        self.stdout.write(self.style.SUCCESS(f"Category Optimization Complete! Success: {cat_success}"))

        # 3. OPTIMIZE BANNERS
        banners = Banner.objects.exclude(image='').exclude(image__isnull=True).order_by('id')
        total_banners = banners.count()
        self.stdout.write(f"\nProcessing {total_banners} banners with images...")
        ban_success = 0

        for b in banners:
            rel_source = str(b.image.name)
            abs_source = os.path.join(media_root, rel_source)
            if not os.path.exists(abs_source):
                continue
            try:
                b_slug = slugify(b.title) or 'banner'
                target_filename = f"{b_slug}_{b.order}.webp"
                target_rel = os.path.join('banners', target_filename)
                target_abs = os.path.join(media_root, target_rel)

                if dry_run:
                    self.stdout.write(f"  [DRY-RUN] Banner #{b.id} ({b.title}) {rel_source} -> {target_rel}")
                    ban_success += 1
                    continue

                with open(abs_source, 'rb') as f:
                    source_bytes = f.read()

                output_buf, _, _ = compress_image_bytes(
                    source_bytes,
                    quality=82,
                    crop_to_square=False,
                    max_dimension=1400
                )
                optimized_data = output_buf.getvalue()

                os.makedirs(os.path.dirname(target_abs), exist_ok=True)
                with open(target_abs, 'wb') as f:
                    f.write(optimized_data)

                if os.path.normpath(abs_source) != os.path.normpath(target_abs):
                    old_files_to_clean.add(abs_source)

                Banner.objects.filter(pk=b.pk).update(image=target_rel)
                ban_success += 1
            except Exception as e:
                self.stdout.write(self.style.ERROR(f"  [ERROR] Banner #{b.id}: {e}"))

        self.stdout.write(self.style.SUCCESS(f"Banner Optimization Complete! Success: {ban_success}"))

        # 4. OPTIONAL SAFE CLEANUP OF UNREFERENCED OLD RAW FILES
        if cleanup_orphans and not dry_run:
            self.stdout.write("\nScanning and cleaning up unreferenced old image files...")
            # Query all currently active image paths across DB to be 1000% safe
            active_paths = set()
            for p in Product.objects.exclude(image_primary='').exclude(image_primary__isnull=True):
                active_paths.add(os.path.normpath(p.image_primary.path))
            for c in Category.objects.exclude(image='').exclude(image__isnull=True):
                active_paths.add(os.path.normpath(c.image.path))
            for b in Banner.objects.exclude(image='').exclude(image__isnull=True):
                active_paths.add(os.path.normpath(b.image.path))

            deleted_count = 0
            for folder in ['images', 'categories', 'banners']:
                folder_path = os.path.join(media_root, folder)
                if not os.path.exists(folder_path):
                    continue
                for fname in os.listdir(folder_path):
                    fpath = os.path.normpath(os.path.join(folder_path, fname))
                    if os.path.isfile(fpath) and fpath not in active_paths:
                        try:
                            os.remove(fpath)
                            deleted_count += 1
                        except Exception as e:
                            self.stdout.write(self.style.WARNING(f"  Could not remove {fpath}: {e}"))
            self.stdout.write(self.style.SUCCESS(f"Deleted {deleted_count} unreferenced old image files."))

        self.stdout.write("\n" + self.style.NOTICE("=" * 65))
        self.stdout.write(self.style.NOTICE(" Optimization Run Finished! "))
        self.stdout.write(self.style.NOTICE("=" * 65) + "\n")
