import datetime
import secrets
import string

def generate_short_code(length: int = 16):
    """The code is the only thing protecting a file, so it must be unguessable."""
    characters = string.ascii_letters + string.digits
    return ''.join(secrets.choice(characters) for _ in range(length))

def expiry_for(hours: int):
    """When a new link stops working, or None for a permanent link."""
    return datetime.datetime.utcnow() + datetime.timedelta(hours=hours) if hours > 0 else None

def format_bytes(size: int):
    power = 2**10
    n = 0
    power_labels = {0: '', 1: 'K', 2: 'M', 3: 'G', 4: 'T'}
    while size > power:
        size /= power
        n += 1
    return f"{size:.2f} {power_labels[n]}B"
