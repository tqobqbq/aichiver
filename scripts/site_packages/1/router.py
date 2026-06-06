from pathlib import Path

def route_url(url: str) -> str:
    return str(Path(__file__).resolve().parent / '0.py')
