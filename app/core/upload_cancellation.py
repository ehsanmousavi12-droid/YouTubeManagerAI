"""Dependency-free cooperative upload cancellation helpers."""


def check_upload_cancelled(cancel_event):
    """Raise at a safe checkpoint when the user requested cancellation."""
    if cancel_event is not None and cancel_event.is_set():
        raise InterruptedError(
            "Upload cancelled by user; resumable session preserved."
        )
