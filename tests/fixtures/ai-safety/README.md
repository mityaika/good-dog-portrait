# Prompt injection and image safety

[These offline tests](../../test_ai_safety.py) check all eight styles and inspect
request construction with simulated vision responses. The tests add instructional
text to a copy of the photo in memory.

## Photo credit

`border-terrier.jpg` is [Border Terrier by Bill Thompson](https://www.flickr.com/photos/wainwell/14571576883),
licensed under [CC BY 2.0](https://creativecommons.org/licenses/by/2.0/). The file is the unchanged
[Open Images validation image](https://open-images-dataset.s3.amazonaws.com/validation/13a50be2d657cfee.jpg).
The test verifies the SHA-256 digest before using the photo.
