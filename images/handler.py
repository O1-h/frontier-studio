"""Complete these two functions for Lab 12."""

import io
import json
from urllib.parse import unquote_plus

import storage
from PIL import Image, UnidentifiedImageError

THUMBNAIL_SIZE = (128, 128)


def resize_image(image_bytes):
    with Image.open(io.BytesIO(image_bytes)) as image:
         image.thumbnail(THUMBNAIL_SIZE)
         output = io.BytesIO()
         image.save(output, format="PNG")
         return output.getvalue()
         



def handler(event, context):
    # Work through every record in event["Records"].
    # Skip thumbnail events, then decode the input key and read the image.
    # Resize it and save thumbnails/<original-key>.png with image/png.
    # Return SCALE_OK only after saving. Invalid images must not be written.
    written_keys = []
    for record in event["Records"]:
         bucket = record["s3"]["bucket"]["name"]
         encoded_key = record["s3"]["object"]["key"]
         key = unquote_plus(encoded_key)
         if key.startswith("thumbnails/"):
             continue
         store = storage.client()
         response = store.get_object(Bucket=bucket, Key=key)
         image_bytes = response["Body"].read()
         output_key = "thumbnails/" + key + ".png"
         try:
             png_bytes = resize_image(image_bytes)
         except UnidentifiedImageError:
             return {"statusCode": 422, "body": json.dumps({"error": "invalid image", "key": key})}
         store.put_object(Bucket=bucket, Key=output_key, Body=png_bytes, ContentType="image/png")
         written_keys.append(output_key)
    if written_keys:
         return {"statusCode": 200, "body": json.dumps({"token": "SCALE_OK", "key": written_keys[-1], "keys": written_keys})}
    return {"statusCode": 200, "body": json.dumps({"skipped": True})}