#!/usr/bin/env python3
"""
Scrape download links for question papers from a DSpace search results page.

Given a URL like:
  http://202.88.225.92/xmlui/search?scope=%2F&query=ect301&rpp=10&sort_by=2&order=DESC&submit=Go

This script will:
- Collect direct "bitstream" download links on the search page (if present)
- Follow each item/handle page to find its "View/Open" (bitstream) links
- Print the unique list of download URLs
- Optionally download the files to a directory

Usage:
  python scrape_question_papers.py "<SEARCH_URL>"
  python scrape_question_papers.py "<SEARCH_URL>" --download-dir ./papers

Notes:
- Be respectful of the site's policies and robots.txt. Use responsibly.
"""

import argparse
import os
import re
import sys
import time
from pathlib import Path
from typing import Iterable, List, Set, Tuple
from urllib.parse import urljoin, urlparse, unquote

import requests
from bs4 import BeautifulSoup

HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; QuestionPaperScraper/1.0; +https://github.com)",
    "Accept-Language": "en-US,en;q=0.9",
}
REQ_TIMEOUT = 20


def get_soup(url: str, session: requests.Session) -> BeautifulSoup:
    resp = session.get(url, headers=HEADERS, timeout=REQ_TIMEOUT)
    resp.raise_for_status()
    return BeautifulSoup(resp.text, "html.parser")


def extract_bitstream_links_from_soup(soup: BeautifulSoup, base_url: str) -> List[Tuple[str, str]]:
    """
    Return list of (absolute_url, link_text) for likely download links.
    Typical DSpace download links contain '/bitstream/' and often end in .pdf.
    """
    results: List[Tuple[str, str]] = []
    for a in soup.select('a[href]'):
        href = a.get("href", "")
        text = (a.get_text(strip=True) or "").strip()
        href_l = href.lower()
        text_l = text.lower()

        is_candidate = (
            "/bitstream/" in href_l
            or href_l.endswith(".pdf")
            or ".pdf?" in href_l
            or "view/open" in text_l
            or "download" in text_l
        )
        if not is_candidate:
            continue

        abs_url = urljoin(base_url, href)
        results.append((abs_url, text or os.path.basename(urlparse(abs_url).path)))
    return results


def extract_item_page_links(soup: BeautifulSoup, base_url: str) -> List[str]:
    """
    Extract item/handle page links from a DSpace search result page.
    """
    links: Set[str] = set()

    # Common patterns
    for a in soup.select('a[href*="/handle/"]'):
        href = a.get("href", "")
        if "/handle/" in href:
            links.add(urljoin(base_url, href))

    # Fallback: artifact titles
    for a in soup.select('div.artifact-title a[href]'):
        href = a.get("href", "")
        if href:
            links.add(urljoin(base_url, href))

    return list(links)


def unique_preserve_order(items: Iterable[str]) -> List[str]:
    seen: Set[str] = set()
    out: List[str] = []
    for x in items:
        if x not in seen:
            seen.add(x)
            out.append(x)
    return out


def sanitize_filename(name: str) -> str:
    name = unquote(name)
    name = name.strip().replace("\n", " ")
    # Remove illegal characters for most filesystems
    name = re.sub(r'[<>:"/\\|?*\x00-\x1F]+', "_", name)
    # Collapse spaces/underscores
    name = re.sub(r"\s+", " ", name).strip()
    if not name:
        name = "download"
    return name


def filename_from_url_or_headers(url: str, headers: dict, fallback: str = "download.pdf") -> str:
    # Content-Disposition
    cd = headers.get("Content-Disposition") or headers.get("content-disposition")
    if cd:
        m = re.search(r'filename\*?=(?:UTF-8\'\')?"?([^";]+)"?', cd, re.IGNORECASE)
        if m:
            return sanitize_filename(m.group(1))

    # URL path
    path = urlparse(url).path
    name = os.path.basename(path)
    if name:
        return sanitize_filename(name)

    return fallback


def download_file(url: str, dest_dir: Path, session: requests.Session) -> Path:
    dest_dir.mkdir(parents=True, exist_ok=True)
    with session.get(url, headers=HEADERS, timeout=REQ_TIMEOUT, stream=True) as r:
        r.raise_for_status()
        filename = filename_from_url_or_headers(url, r.headers)
        # Ensure extension exists
        if not os.path.splitext(filename)[1]:
            # Guess PDF if none
            filename += ".pdf"
        out_path = dest_dir / filename

        # If exists, append counter
        counter = 1
        base, ext = os.path.splitext(filename)
        while out_path.exists():
            out_path = dest_dir / f"{base} ({counter}){ext}"
            counter += 1

        with open(out_path, "wb") as f:
            for chunk in r.iter_content(chunk_size=1 << 14):
                if chunk:
                    f.write(chunk)
    return out_path


def scrape_download_links(search_url: str, session: requests.Session, delay: float = 0.6) -> List[str]:
    base_url = f"{urlparse(search_url).scheme}://{urlparse(search_url).netloc}"
    soup = get_soup(search_url, session)

    # First, collect any direct bitstream links on the search results page
    direct_links = [u for (u, _) in extract_bitstream_links_from_soup(soup, base_url)]

    # Then, follow item pages and collect bitstream links
    item_pages = extract_item_page_links(soup, base_url)
    bitstream_links: List[str] = []
    for idx, item_url in enumerate(item_pages, start=1):
        try:
            time.sleep(delay)
            item_soup = get_soup(item_url, session)
            found = extract_bitstream_links_from_soup(item_soup, base_url)
            bitstream_links.extend(u for (u, _) in found)
        except Exception as e:
            print(f"[warn] Failed to process item page {item_url}: {e}", file=sys.stderr)

    all_links = unique_preserve_order(direct_links + bitstream_links)
    return all_links


def main():
    parser = argparse.ArgumentParser(description="Scrape DSpace question paper download links from a search page.")
    parser.add_argument("url", help="DSpace search results URL")
    parser.add_argument("--download-dir", type=str, default="", help="Directory to download files into (optional)")
    parser.add_argument("--delay", type=float, default=0.6, help="Delay (seconds) between item page requests")
    args = parser.parse_args()

    session = requests.Session()

    try:
        links = scrape_download_links(args.url, session=session, delay=args.delay)
    except Exception as e:
        print(f"[error] Failed to scrape links: {e}", file=sys.stderr)
        sys.exit(1)

    if not links:
        print("No download links found.")
        return

    print("Found download links:")
    for u in links:
        print(u)

    if args.download_dir:
        dest = Path(args.download_dir)
        print(f"\nDownloading to: {dest.resolve()}")
        for u in links:
            try:
                path = download_file(u, dest, session)
                print(f"Downloaded: {path}")
                time.sleep(0.3)
            except Exception as e:
                print(f"[warn] Failed to download {u}: {e}", file=sys.stderr)


if __name__ == "__main__":
    main()