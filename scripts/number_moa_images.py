"""Number the images of Models of Authority: face, dorse, then seals.

For a site already running this data; see "Updating an existing Models of Authority site" in the README.
Reads the numbers it would give; WRITE=1 saves them. Safe to repeat: parts where any image has a number
are left alone, and images whose locus starts with none of the three words get none.
"""

from collections import Counter
import os

from apps.manuscripts.models import ItemImage, ItemPart

SIDES = ("face", "dorse", "seal")


def side(image):
    locus = (image.locus or "").lower()
    return next((position for position, word in enumerate(SIDES) if locus.startswith(word)), None)


parts = {}
images = ItemImage.objects.filter(item_part_id__gte=ItemPart.FIRST_REAL_ID)
for image in images.order_by("item_part_id", "locus", "id"):
    parts.setdefault(image.item_part_id, []).append(image)

numbered, unknown, skipped = [], Counter(), 0
for part_images in parts.values():
    if any(image.sequence is not None for image in part_images):
        skipped += 1
        continue
    known = [image for image in part_images if side(image) is not None]
    for number, image in enumerate(sorted(known, key=side), 1):
        image.sequence = number
        numbered.append(image)
    unknown.update(image.locus for image in part_images if side(image) is None)

print(f"{len(parts)} parts, {skipped} already numbered, {len(numbered)} images to number")
if unknown:
    print("Left without a number:", dict(unknown))
if os.environ.get("WRITE") == "1":
    ItemImage.objects.bulk_update(numbered, ["sequence"], batch_size=500)
    print("Saved")
else:
    print("Nothing saved; run with WRITE=1 to save")
