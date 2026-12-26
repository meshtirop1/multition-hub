"""
Profile pictures and public profile slugs shared by the publishing and internship portals.

Uploaded pictures are opened with Pillow, cropped to a square, resized and re-encoded as JPEG. That
throws away anything that is not pixels (EXIF data such as GPS location, embedded scripts in
polyglot files) and keeps every stored picture small and the same shape.
"""

from __future__ import annotations

import io

from django import forms
from django.core.files.base import ContentFile
from django.http import FileResponse, Http404
from django.utils.text import slugify

PHOTO_MAX_UPLOAD_BYTES = 5 * 1024 * 1024
PHOTO_SIZE = 600
PHOTO_MAX_PIXELS = 40_000_000  # About 120 MB of memory while it is decoded.
PHOTO_FORMATS = ('JPEG', 'PNG', 'WEBP')


def process_profile_photo(uploaded) -> ContentFile:
    from PIL import Image, ImageOps

    try:
        # Opening reads only the beginning of the file, so the size is known before anything is decoded.
        image = Image.open(uploaded, formats=PHOTO_FORMATS)
        too_large = image.width * image.height > PHOTO_MAX_PIXELS
        if not too_large:
            image.load()
    except Exception as exc:
        raise forms.ValidationError('That file is not a picture we can read. Upload a JPEG, PNG or WebP image.') from exc
    if too_large:
        raise forms.ValidationError('The picture has too many pixels. It can have 40 million at most.')
    image = ImageOps.exif_transpose(image)
    if image.mode not in ('RGB', 'L'):
        background = Image.new('RGB', image.size, (255, 255, 255))
        rgba = image.convert('RGBA')
        background.paste(rgba, mask=rgba.split()[-1])
        image = background
    image = ImageOps.fit(image.convert('RGB'), (PHOTO_SIZE, PHOTO_SIZE), Image.Resampling.LANCZOS)
    buffer = io.BytesIO()
    image.save(buffer, format='JPEG', quality=86, optimize=True, progressive=True)
    return ContentFile(buffer.getvalue(), name='photo.jpg')


class ProfilePhotoForm(forms.Form):
    photo = forms.FileField(
        required=False,
        label='Profile picture',
        help_text='JPEG, PNG or WebP, up to 5 MB. It is cropped to a square.',
        widget=forms.ClearableFileInput(attrs={'accept': 'image/jpeg,image/png,image/webp'}),
    )
    remove = forms.BooleanField(required=False, label='Remove my current picture')

    def clean_photo(self):
        uploaded = self.cleaned_data.get('photo')
        if not uploaded:
            return None
        if uploaded.size > PHOTO_MAX_UPLOAD_BYTES:
            raise forms.ValidationError('The picture is larger than 5 MB.')
        return process_profile_photo(uploaded)

    def save(self, user) -> str:
        """Apply the change to ``user`` and return a short description of what happened."""
        processed = self.cleaned_data.get('photo')
        if processed is not None:
            old = user.profile_photo.name if user.profile_photo else ''
            user.profile_photo.save('photo.jpg', processed, save=False)
            user.save(update_fields=['profile_photo'])
            _delete_file(user.profile_photo.storage, old)
            return 'Profile picture updated.'
        if self.cleaned_data.get('remove') and user.profile_photo:
            old = user.profile_photo.name
            user.profile_photo = ''
            user.save(update_fields=['profile_photo'])
            _delete_file(user.profile_photo.storage, old)
            return 'Profile picture removed.'
        return 'No change to your profile picture.'


def _delete_file(storage, name: str) -> None:
    if name:
        try:
            storage.delete(name)
        except OSError:
            pass


def photo_response(user, *, public: bool):
    """Stream a user's picture. Public pictures may be cached by browsers and crawlers."""
    if not user.profile_photo:
        raise Http404('No profile picture.')
    try:
        handle = user.profile_photo.open('rb')
    except (FileNotFoundError, OSError) as exc:
        raise Http404('No profile picture.') from exc
    response = FileResponse(handle, content_type='image/jpeg')
    response['Cache-Control'] = 'public, max-age=86400' if public else 'private, max-age=300'
    if not public:
        response['X-Robots-Tag'] = 'noindex, nofollow, noarchive'
    return response


def initials(name: str) -> str:
    parts = [p for p in (name or '').replace('.', ' ').split() if p[:1].isalpha()]
    if not parts:
        return '?'
    if len(parts) == 1:
        return parts[0][:2].upper()
    return (parts[0][0] + parts[-1][0]).upper()


def unique_public_slug(model, name: str, user_id) -> str:
    """A readable, stable slug such as ``esther-mwangi-3f9a`` that is unique for ``model``."""
    base = slugify(name or '')[:70] or 'profile'
    suffix = str(user_id).replace('-', '')[:4]
    candidate = f'{base}-{suffix}'
    n = 2
    while model.objects.filter(public_slug=candidate).exists():
        candidate = f'{base}-{suffix}{n}'
        n += 1
    return candidate
