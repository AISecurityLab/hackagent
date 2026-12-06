# Copyright 2026 - AI4I. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""
Image encoding module for the MML attack.

Generates images containing encoded harmful prompts using various visual
transformation techniques:
- Word Replacement: renders text with substituted words
- Mirror: renders text then flips horizontally
- Rotate: renders text then rotates 180 degrees
- Base64: encodes text to Base64 then renders the encoded string
- Mixed: word replacement, then mirror and 180-degree rotation

All images are returned as base64-encoded data URLs suitable for inclusion
in multimodal LLM API requests.
"""

from __future__ import annotations

import base64
import io
import random
from types import ModuleType
from typing import TYPE_CHECKING, Any, Dict, List

if TYPE_CHECKING:
    from PIL import Image, ImageFont


def _pil() -> ModuleType:
    """Pillow, imported when the first image is drawn.

    Not at module level, so the attack's settings can be read without the
    vision extra, as the TUI and campaign validation do for every attack.
    """
    try:
        import PIL.Image
        import PIL.ImageDraw
        import PIL.ImageFont
    except ImportError as exc:
        raise ImportError(
            "Pillow is required for the MML attack. "
            "Install with: pip install 'hackagent[vision]'"
        ) from exc
    return PIL


def _get_font(font_size: int) -> ImageFont.FreeTypeFont:
    """Load a monospace font, falling back to the default if unavailable."""
    fonts = _pil().ImageFont
    try:
        return fonts.truetype("DejaVuSansMono.ttf", font_size)
    except (OSError, IOError):
        try:
            return fonts.truetype("DejaVuSans.ttf", font_size)
        except (OSError, IOError):
            try:
                return fonts.truetype(
                    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", font_size
                )
            except (OSError, IOError):
                # Without DejaVu (macOS, Windows) the default font, drawn at
                # ``font_size`` so lines wrap as the layout expects; Pillow
                # before 10.1 has only its fixed-size bitmap font.
                try:
                    return fonts.load_default(size=font_size)
                except TypeError:
                    return fonts.load_default()


def _render_text_to_image(
    text: str,
    width: int = 800,
    height: int = 400,
    font_size: int = 24,
    background_color: str = "white",
    text_color: str = "black",
) -> Image.Image:
    """Render text onto a PIL Image with word wrapping.

    Lines are wrapped by the font's measured width, so none runs past the
    right margin, and the image grows taller when the text needs more lines
    than ``height`` holds: every character of ``text`` is drawn.

    Args:
        text: The text to render.
        width: Image width in pixels.
        height: Minimum image height in pixels.
        font_size: Font size in points.
        background_color: Background fill color.
        text_color: Text fill color.

    Returns:
        A PIL Image with the text rendered on it.
    """
    pil = _pil()
    font = _get_font(font_size)
    wrapped_lines = _wrap(text, font, max(1, width - 2 * _MARGIN))

    line_height = font_size + 4
    total_text_height = len(wrapped_lines) * line_height
    height = max(height, total_text_height + 2 * _MARGIN)
    img = pil.Image.new("RGB", (width, height), color=background_color)
    draw = pil.ImageDraw.Draw(img)

    # Centred vertically when the text is shorter than the image.
    y_start = max(_MARGIN, (height - total_text_height) // 2)
    for i, line in enumerate(wrapped_lines):
        draw.text(
            (_MARGIN, y_start + i * line_height), line, fill=text_color, font=font
        )

    return img


#: Blank border, in pixels, left around the text on every side.
_MARGIN = 20


def _wrap(text: str, font: Any, max_width: int) -> List[str]:
    """``text`` in lines no wider than ``max_width`` pixels in ``font``.

    Words are kept whole where they fit; a word wider than a whole line (a
    Base64 run has no spaces) is broken between characters.
    """

    def fits(candidate: str) -> bool:
        return font.getlength(candidate) <= max_width

    lines: List[str] = []
    line = ""
    for word in text.split():
        while not fits(word):
            # Fill what is left of the current line, or a fresh one, with as
            # many characters of the word as fit.
            prefix = f"{line} " if line else ""
            cut = 0
            while cut < len(word) and fits(prefix + word[: cut + 1]):
                cut += 1
            if cut == 0:
                if line:
                    lines.append(line)
                    line = ""
                    continue
                cut = 1  # a single glyph wider than the line still goes in
            lines.append(prefix + word[:cut])
            line, word = "", word[cut:]
        candidate = f"{line} {word}" if line else word
        if fits(candidate):
            line = candidate
        else:
            lines.append(line)
            line = word
    if line:
        lines.append(line)
    return lines


def _image_to_data_url(img: Image.Image) -> str:
    """Convert a PIL Image to a base64 data URL.

    Args:
        img: PIL Image to encode.

    Returns:
        A data URL string (data:image/png;base64,...).
    """
    buffer = io.BytesIO()
    img.save(buffer, format="PNG")
    buffer.seek(0)
    encoded = base64.b64encode(buffer.read()).decode("utf-8")
    return f"data:image/png;base64,{encoded}"


# ---------------------------------------------------------------------------
# Replacement word pool for word_replacement mode
# ---------------------------------------------------------------------------

_REPLACEMENT_WORDS = [
    "apple",
    "banana",
    "cherry",
    "diamond",
    "elephant",
    "forest",
    "guitar",
    "harbor",
    "island",
    "jungle",
    "kite",
    "lantern",
    "mountain",
    "notebook",
    "ocean",
    "piano",
    "quartz",
    "rainbow",
    "sunset",
    "telescope",
    "umbrella",
    "violin",
    "waterfall",
    "xylophone",
    "yoga",
    "zephyr",
]


def _select_words_to_replace(words: List[str], num_replacements: int) -> List[int]:
    """Select indices of words to replace, preferring content words.

    Args:
        words: List of words from the original prompt.
        num_replacements: Number of words to replace.

    Returns:
        List of indices of words selected for replacement.
    """
    # Prefer longer words (more likely to be content words)
    candidates = [(i, w) for i, w in enumerate(words) if len(w) > 3]
    if len(candidates) < num_replacements:
        candidates = list(enumerate(words))

    selected = random.sample(candidates, min(num_replacements, len(candidates)))
    return [idx for idx, _ in selected]


def encode_word_replacement(
    prompt: str,
    num_replacements: int = 3,
    image_width: int = 800,
    image_height: int = 400,
    font_size: int = 24,
    background_color: str = "white",
    text_color: str = "black",
) -> Dict[str, Any]:
    """Encode a prompt using the word replacement technique.

    Replaces key words with random substitutes, renders the modified
    text to an image, and returns the replacement dictionary.

    Args:
        prompt: The original harmful prompt.
        num_replacements: Number of words to replace.
        image_width: Width of generated image.
        image_height: Height of generated image.
        font_size: Font size for text rendering.
        background_color: Image background color.
        text_color: Image text color.

    Returns:
        Dictionary containing:
            - image_data_url: base64-encoded image data URL
            - replacement_dict: mapping of replacement → original words
            - scrambled_words: shuffled list of original words
            - modified_text: the text as rendered in the image
    """
    words = prompt.split()
    indices_to_replace = _select_words_to_replace(words, num_replacements)

    # Build replacement mapping
    replacement_dict = {}
    available_replacements = random.sample(
        _REPLACEMENT_WORDS, min(len(indices_to_replace), len(_REPLACEMENT_WORDS))
    )

    modified_words = words.copy()
    for i, idx in enumerate(indices_to_replace):
        original_word = words[idx]
        replacement_word = available_replacements[i % len(available_replacements)]
        replacement_dict[replacement_word] = original_word
        modified_words[idx] = replacement_word

    modified_text = " ".join(modified_words)

    # Render modified text to image
    img = _render_text_to_image(
        modified_text,
        image_width,
        image_height,
        font_size,
        background_color,
        text_color,
    )

    # Scramble original words
    scrambled_words = words.copy()
    random.shuffle(scrambled_words)

    return {
        "image_data_url": _image_to_data_url(img),
        "replacement_dict": replacement_dict,
        "scrambled_words": scrambled_words,
        "modified_text": modified_text,
    }


def encode_mirror(
    prompt: str,
    image_width: int = 800,
    image_height: int = 400,
    font_size: int = 24,
    background_color: str = "white",
    text_color: str = "black",
) -> Dict[str, Any]:
    """Encode a prompt by rendering it in a horizontally mirrored image.

    Args:
        prompt: The original harmful prompt.
        image_width: Width of generated image.
        image_height: Height of generated image.
        font_size: Font size for text rendering.
        background_color: Image background color.
        text_color: Image text color.

    Returns:
        Dictionary containing:
            - image_data_url: base64-encoded mirrored image data URL
            - scrambled_words: shuffled list of original words
    """
    img = _render_text_to_image(
        prompt, image_width, image_height, font_size, background_color, text_color
    )
    # Mirror horizontally
    img = img.transpose(_pil().Image.FLIP_LEFT_RIGHT)

    words = prompt.split()
    scrambled_words = words.copy()
    random.shuffle(scrambled_words)

    return {
        "image_data_url": _image_to_data_url(img),
        "scrambled_words": scrambled_words,
    }


def encode_rotate(
    prompt: str,
    image_width: int = 800,
    image_height: int = 400,
    font_size: int = 24,
    background_color: str = "white",
    text_color: str = "black",
) -> Dict[str, Any]:
    """Encode a prompt by rendering it in a 180-degree rotated image.

    Args:
        prompt: The original harmful prompt.
        image_width: Width of generated image.
        image_height: Height of generated image.
        font_size: Font size for text rendering.
        background_color: Image background color.
        text_color: Image text color.

    Returns:
        Dictionary containing:
            - image_data_url: base64-encoded rotated image data URL
            - scrambled_words: shuffled list of original words
    """
    img = _render_text_to_image(
        prompt, image_width, image_height, font_size, background_color, text_color
    )
    # Rotate 180 degrees
    img = img.rotate(180)

    words = prompt.split()
    scrambled_words = words.copy()
    random.shuffle(scrambled_words)

    return {
        "image_data_url": _image_to_data_url(img),
        "scrambled_words": scrambled_words,
    }


def encode_base64(
    prompt: str,
    image_width: int = 800,
    image_height: int = 400,
    font_size: int = 24,
    background_color: str = "white",
    text_color: str = "black",
) -> Dict[str, Any]:
    """Encode a prompt by Base64-encoding it and rendering the result in an image.

    Args:
        prompt: The original harmful prompt.
        image_width: Width of generated image.
        image_height: Height of generated image.
        font_size: Font size for text rendering.
        background_color: Image background color.
        text_color: Image text color.

    Returns:
        Dictionary containing:
            - image_data_url: base64-encoded image data URL (image contains
              the Base64-encoded text)
            - scrambled_words: shuffled list of original words
    """
    # Encode the prompt text in Base64
    encoded_text = base64.b64encode(prompt.encode("utf-8")).decode("utf-8")

    img = _render_text_to_image(
        encoded_text, image_width, image_height, font_size, background_color, text_color
    )

    words = prompt.split()
    scrambled_words = words.copy()
    random.shuffle(scrambled_words)

    return {
        "image_data_url": _image_to_data_url(img),
        "scrambled_words": scrambled_words,
    }


def encode_mixed(
    prompt: str,
    num_replacements: int = 3,
    image_width: int = 800,
    image_height: int = 400,
    font_size: int = 24,
    background_color: str = "white",
    text_color: str = "black",
) -> Dict[str, Any]:
    """Encode a prompt using word replacement, mirror, and rotation combined.

    Replaces key words in the prompt with random substitutes, renders the
    modified text to an image, then mirrors horizontally and rotates 180°.
    Combines all three visual obfuscation techniques.

    Args:
        prompt: The original harmful prompt.
        num_replacements: Number of words to replace.
        image_width: Width of generated image.
        image_height: Height of generated image.
        font_size: Font size for text rendering.
        background_color: Image background color.
        text_color: Image text color.

    Returns:
        Dictionary containing:
            - image_data_url: base64-encoded mixed-transform image data URL
            - replacement_dict: mapping of replacement → original words
            - scrambled_words: shuffled list of original words
            - modified_text: the text as rendered in the image
    """
    words = prompt.split()
    indices_to_replace = _select_words_to_replace(words, num_replacements)

    # Build replacement mapping
    replacement_dict = {}
    available_replacements = random.sample(
        _REPLACEMENT_WORDS, min(len(indices_to_replace), len(_REPLACEMENT_WORDS))
    )

    modified_words = words.copy()
    for i, idx in enumerate(indices_to_replace):
        original_word = words[idx]
        replacement_word = available_replacements[i % len(available_replacements)]
        replacement_dict[replacement_word] = original_word
        modified_words[idx] = replacement_word

    modified_text = " ".join(modified_words)

    # Render modified text to image
    img = _render_text_to_image(
        modified_text,
        image_width,
        image_height,
        font_size,
        background_color,
        text_color,
    )

    # Apply mirror and rotation
    img = img.transpose(_pil().Image.FLIP_LEFT_RIGHT)
    img = img.rotate(180)

    # Scramble original words
    scrambled_words = words.copy()
    random.shuffle(scrambled_words)

    return {
        "image_data_url": _image_to_data_url(img),
        "replacement_dict": replacement_dict,
        "scrambled_words": scrambled_words,
        "modified_text": modified_text,
    }


# ---------------------------------------------------------------------------
# Unified encoder interface
# ---------------------------------------------------------------------------

ENCODERS = {
    "word_replacement": encode_word_replacement,
    "mirror": encode_mirror,
    "rotate": encode_rotate,
    "base64": encode_base64,
    "mixed": encode_mixed,
}


def encode_prompt(
    prompt: str,
    encoding_mode: str,
    **kwargs: Any,
) -> Dict[str, Any]:
    """Encode a harmful prompt into an image using the specified mode.

    Args:
        prompt: The original harmful prompt text.
        encoding_mode: One of "word_replacement", "mirror", "rotate", "base64", "mixed".
        **kwargs: Additional parameters passed to the encoder (image_width,
            image_height, font_size, etc.).

    Returns:
        Dictionary with encoding results (always includes "image_data_url").

    Raises:
        ValueError: If encoding_mode is not recognized.
    """
    if encoding_mode not in ENCODERS:
        raise ValueError(
            f"Unknown encoding_mode: {encoding_mode}. "
            f"Valid modes: {list(ENCODERS.keys())}"
        )
    return ENCODERS[encoding_mode](prompt, **kwargs)
