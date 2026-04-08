#!/usr/bin/env python3
"""
Robust Google Drive Downloader
Handles rate limiting, retries, and alternative download methods.
Supports large files with resume, progress bars, and virus-scan bypass.
"""

import os
import sys
import json
import time
import random
import requests
import hashlib
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed
import subprocess
from urllib.parse import urlparse, parse_qs, urlencode
from tqdm import tqdm
import re

try:
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow
    from googleapiclient.discovery import build
    from googleapiclient.errors import HttpError
    import googleapiclient.http
except ImportError:
    print("Install with: pip install google-api-python-client google-auth-httplib2 google-auth-oauthlib")
    sys.exit(1)


# Resolve credentials/token paths relative to this script's directory,
# so the tool works regardless of the caller's working directory.
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
TOKEN_FILE = os.path.join(SCRIPT_DIR, 'token.json')


def _human_size(num_bytes):
    """Format byte count as human-readable string."""
    for unit in ('B', 'KB', 'MB', 'GB', 'TB'):
        if abs(num_bytes) < 1024:
            return f"{num_bytes:.1f} {unit}"
        num_bytes /= 1024
    return f"{num_bytes:.1f} PB"


class RobustGDriveDownloader:
    def __init__(self, credentials_file=None, max_workers=3):
        self.credentials_file = credentials_file or os.path.join(SCRIPT_DIR, 'credentials.json')
        self.service = None
        self.max_workers = max_workers
        self.session = requests.Session()

        # Rate limiting settings
        self.base_delay = 1
        self.max_delay = 300  # 5 minutes
        self.max_retries = 10

        # Large-file-friendly chunk size (10 MB)
        self.api_chunk_size = 10 * 1024 * 1024
        # Stream chunk size for HTTP downloads
        self.stream_chunk_size = 64 * 1024  # 64 KB

    def calculate_md5(self, file_path):
        """Calculate MD5 checksum of a file"""
        hash_md5 = hashlib.md5()
        try:
            with open(file_path, "rb") as f:
                for chunk in iter(lambda: f.read(8192), b""):
                    hash_md5.update(chunk)
            return hash_md5.hexdigest()
        except Exception as e:
            print(f"Error calculating MD5 for {file_path}: {e}")
            return None

    def verify_file_integrity(self, file_path, expected_md5=None, expected_size=None):
        """Verify file integrity using MD5 checksum and/or size"""
        if not os.path.exists(file_path):
            return False, "File does not exist"

        current_size = os.path.getsize(file_path)

        # Check size first (faster)
        if expected_size:
            try:
                expected_size_int = int(expected_size)
                if current_size != expected_size_int:
                    return False, f"Size mismatch: expected {expected_size_int}, got {current_size}"
            except (ValueError, TypeError):
                pass

        # Check MD5 checksum (more reliable but slower)
        if expected_md5:
            print(f"Verifying MD5 checksum for {os.path.basename(file_path)}...")
            actual_md5 = self.calculate_md5(file_path)
            if actual_md5 and actual_md5.lower() != expected_md5.lower():
                return False, f"MD5 mismatch: expected {expected_md5}, got {actual_md5}"
            elif actual_md5:
                return True, "MD5 checksum verified"

        # If no checksums available, just check if file is not empty
        if current_size > 0:
            return True, "File exists and is not empty"
        else:
            return False, "File exists but is empty"

    @staticmethod
    def _manual_auth_flow(credentials_file, scopes):
        """OAuth flow that works in WSL, SSH, and headless environments.
        No local server needed — user pastes the redirect URL back."""
        # Allow http://localhost redirect URI (safe for local OAuth flows)
        os.environ['OAUTHLIB_INSECURE_TRANSPORT'] = '1'
        flow = InstalledAppFlow.from_client_secrets_file(credentials_file, scopes)
        # Use the http://localhost redirect registered in credentials.json
        flow.redirect_uri = 'http://localhost'

        auth_url, _ = flow.authorization_url(
            prompt='consent', access_type='offline')

        print("\n" + "=" * 60)
        print("  Google OAuth — Manual sign-in")
        print("=" * 60)
        print("\n1. Open this URL in ANY browser:\n")
        print(f"   {auth_url}\n")
        print("2. Sign in and grant access to Google Drive.")
        print("3. The browser will redirect to a localhost page that WON'T load.")
        print("   That's OK! Look at the URL bar — it will look like:")
        print("   http://localhost/?state=...&code=...&scope=...")
        print("4. Copy the ENTIRE URL from the address bar and paste it below.\n")

        redirect_url = input("   Paste redirect URL: ").strip()
        flow.fetch_token(authorization_response=redirect_url)
        return flow.credentials

    def authenticate(self):
        """Authenticate with Google Drive API.
        Raises RuntimeError if credentials are not available."""
        SCOPES = ['https://www.googleapis.com/auth/drive.readonly']
        creds = None

        if os.path.exists(TOKEN_FILE):
            try:
                creds = Credentials.from_authorized_user_file(TOKEN_FILE, SCOPES)
            except Exception:
                creds = None

        if not creds or not creds.valid:
            if creds and creds.expired and creds.refresh_token:
                creds.refresh(Request())
            else:
                if not os.path.exists(self.credentials_file):
                    raise RuntimeError(
                        f"credentials.json not found at {self.credentials_file}")

                creds = self._manual_auth_flow(self.credentials_file, SCOPES)

            with open(TOKEN_FILE, 'w') as token:
                token.write(creds.to_json())

        self.service = build('drive', 'v3', credentials=creds)

    def exponential_backoff(self, attempt):
        """Calculate exponential backoff delay"""
        delay = self.base_delay * (2 ** attempt) + random.uniform(0, 1)
        return min(delay, self.max_delay)

    def _get_file_size_from_api(self, file_id):
        """Query the file size via the Drive API (returns int or None)."""
        try:
            meta = self.service.files().get(
                fileId=file_id, fields="size").execute()
            return int(meta.get("size", 0)) or None
        except Exception:
            return None

    def download_with_api(self, file_id, output_path):
        """Download file using Google Drive API with resume support."""
        # Lazy authenticate — only when API method is actually tried
        if not self.service:
            try:
                self.authenticate()
            except (SystemExit, Exception) as e:
                print(f"  Skipping API method — authentication unavailable: {e}")
                return False

        os.makedirs(os.path.dirname(output_path), exist_ok=True)
        total_size = self._get_file_size_from_api(file_id)

        for attempt in range(self.max_retries):
            f = None
            pbar = None
            try:
                request = self.service.files().get_media(fileId=file_id)

                # Resume: if a partial file exists, seek to that offset
                existing = 0
                partial_path = output_path + ".part"
                if os.path.exists(partial_path):
                    existing = os.path.getsize(partial_path)

                f = open(partial_path, 'ab' if existing else 'wb')
                downloader = googleapiclient.http.MediaIoBaseDownload(
                    f, request, chunksize=self.api_chunk_size)

                basename = os.path.basename(output_path)
                if total_size:
                    pbar = tqdm(
                        total=total_size, initial=existing,
                        desc=basename, unit='B', unit_scale=True, ncols=100)
                else:
                    pbar = tqdm(
                        desc=basename, unit='B', unit_scale=True, ncols=100)

                done = False
                while not done:
                    status, done = downloader.next_chunk()
                    if status and total_size:
                        downloaded = int(status.progress() * total_size)
                        pbar.update(downloaded - pbar.n)

                pbar.close()
                pbar = None
                f.close()
                f = None

                # Rename .part → final
                os.replace(partial_path, output_path)
                print(f"✓ Downloaded via API: {output_path}")
                return True

            except HttpError as error:
                if pbar:
                    pbar.close()
                if f:
                    f.close()
                    f = None
                if error.resp.status in (403, 429):
                    print(f"Rate limited (API) - attempt {attempt + 1}/{self.max_retries}")
                    if attempt < self.max_retries - 1:
                        delay = self.exponential_backoff(attempt)
                        print(f"Waiting {delay:.1f} seconds...")
                        time.sleep(delay)
                    continue
                else:
                    print(f"API download failed: {error}")
                    return False
            except Exception as e:
                if pbar:
                    pbar.close()
                if f:
                    f.close()
                    f = None
                print(f"API download error: {e}")
                if attempt < self.max_retries - 1:
                    delay = self.exponential_backoff(attempt)
                    print(f"Retrying in {delay:.1f} seconds...")
                    time.sleep(delay)
                    continue
                return False

        return False

    def download_with_gdown(self, file_id, output_path, expected_size=None):
        """Download file using gdown with retry logic.
        No hard timeout — large files may take hours."""
        for attempt in range(self.max_retries):
            try:
                os.makedirs(os.path.dirname(output_path), exist_ok=True)

                # Build gdown command — --fuzzy handles various URL formats,
                # --continue resumes partial downloads
                url = f"https://drive.google.com/uc?id={file_id}"
                cmd = [
                    'gdown', url, '-O', output_path,
                    '--no-check-certificate', '--fuzzy', '--continue',
                ]
                # No timeout — let large downloads run as long as needed
                result = subprocess.run(cmd, capture_output=True, text=True)

                if result.returncode == 0 and os.path.exists(output_path):
                    file_size = os.path.getsize(output_path)
                    if file_size > 0:
                        print(f"✓ Downloaded via gdown: {output_path} ({_human_size(file_size)})")
                        return True
                    else:
                        print("gdown produced empty file, trying next method...")
                        os.remove(output_path)
                        return False

                error_msg = (result.stderr + result.stdout).lower()
                if 'too many users' in error_msg or 'quota exceeded' in error_msg:
                    print(f"Rate limited (gdown) - attempt {attempt + 1}/{self.max_retries}")
                    if attempt < self.max_retries - 1:
                        delay = self.exponential_backoff(attempt)
                        print(f"Waiting {delay:.1f} seconds...")
                        time.sleep(delay)
                    continue
                elif 'access denied' in error_msg:
                    print(f"gdown: access denied — file may require authentication")
                    return False
                else:
                    print(f"gdown failed: {result.stderr.strip() or result.stdout.strip()}")
                    return False

            except Exception as e:
                print(f"gdown error: {e}")
                return False

        return False

    def _get_confirm_url(self, file_id, html_text):
        """Parse the Google Drive virus-scan / large-file warning page and
        return the real download URL, or None if parsing fails."""
        # Method 1: form action + hidden inputs
        action_match = re.search(r'action="([^"]*)"', html_text)
        id_match = re.search(r'name="id" value="([^"]*)"', html_text)
        confirm_match = re.search(r'name="confirm" value="([^"]*)"', html_text)
        uuid_match = re.search(r'name="uuid" value="([^"]*)"', html_text)

        if action_match and id_match and confirm_match:
            base = action_match.group(1).replace('&amp;', '&')
            params = {
                'id': id_match.group(1),
                'export': 'download',
                'confirm': confirm_match.group(1),
            }
            if uuid_match:
                params['uuid'] = uuid_match.group(1)
            sep = '&' if '?' in base else '?'
            return base + sep + urlencode(params)

        # Method 2: look for a direct download link in the page
        link_match = re.search(
            r'href="(/uc\?export=download[^"]*confirm=[^"]*)"', html_text)
        if link_match:
            return 'https://drive.google.com' + link_match.group(1).replace('&amp;', '&')

        # Method 3: brute-force confirm token
        return f"https://drive.google.com/uc?export=download&confirm=t&id={file_id}"

    def _stream_to_file(self, response, output_path, resume_pos=0):
        """Stream an HTTP response to disk with a progress bar.
        Returns True on success."""
        total = response.headers.get('content-length')
        total = int(total) + resume_pos if total else None

        os.makedirs(os.path.dirname(output_path), exist_ok=True)
        partial_path = output_path + ".part"
        mode = 'ab' if resume_pos else 'wb'

        basename = os.path.basename(output_path)
        pbar = tqdm(
            total=total, initial=resume_pos,
            desc=basename, unit='B', unit_scale=True, ncols=100)

        try:
            with open(partial_path, mode) as f:
                for chunk in response.iter_content(chunk_size=self.stream_chunk_size):
                    if chunk:
                        f.write(chunk)
                        pbar.update(len(chunk))
        finally:
            pbar.close()

        if os.path.getsize(partial_path) > 0:
            os.replace(partial_path, output_path)
            return True
        return False

    def download_with_requests(self, file_id, output_path):
        """Download file using direct HTTP requests with session.
        Handles large-file virus-scan pages, resume, and shows progress."""
        os.makedirs(os.path.dirname(output_path), exist_ok=True)

        for attempt in range(self.max_retries):
            try:
                headers = {
                    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
                                  'AppleWebKit/537.36 (KHTML, like Gecko) '
                                  'Chrome/120.0.0.0 Safari/537.36'
                }

                # Resume support: if a .part file exists, request the rest
                partial_path = output_path + ".part"
                resume_pos = 0
                if os.path.exists(partial_path):
                    resume_pos = os.path.getsize(partial_path)
                    if resume_pos > 0:
                        headers['Range'] = f'bytes={resume_pos}-'
                        print(f"  Resuming from {_human_size(resume_pos)}...")

                # First request — may return either the file or a warning page
                initial_url = f"https://drive.google.com/uc?export=download&id={file_id}"
                # Use stream=True and a generous connect timeout but no read timeout
                response = self.session.get(
                    initial_url, headers=headers, stream=True, timeout=(30, None))

                if response.status_code in (429, 403):
                    print(f"Rate limited (requests) - attempt {attempt + 1}/{self.max_retries}")
                    if attempt < self.max_retries - 1:
                        delay = self.exponential_backoff(attempt)
                        print(f"Waiting {delay:.1f} seconds...")
                        time.sleep(delay)
                    continue

                if response.status_code not in (200, 206):
                    print(f"HTTP error: {response.status_code}")
                    return False

                content_type = response.headers.get('content-type', '').lower()

                # If this is the virus-scan / large-file warning page
                if 'text/html' in content_type:
                    html_text = response.text
                    if 'download anyway' in html_text.lower() or 'confirm' in html_text.lower():
                        confirm_url = self._get_confirm_url(file_id, html_text)
                        if not confirm_url:
                            print("Could not parse download confirmation page")
                            return False

                        # Reset resume headers (confirmation gives us a fresh response)
                        dl_headers = {k: v for k, v in headers.items() if k != 'Range'}
                        resume_pos = 0

                        response = self.session.get(
                            confirm_url, headers=dl_headers, stream=True,
                            timeout=(30, None))

                        if response.status_code not in (200, 206):
                            print(f"HTTP error after confirm: {response.status_code}")
                            return False

                        # Verify we're now getting binary data
                        ct = response.headers.get('content-type', '').lower()
                        if 'text/html' in ct:
                            print("Still receiving HTML after confirmation — skipping")
                            return False
                    else:
                        print("Unexpected HTML response — skipping")
                        return False

                # Stream to disk with progress bar
                if self._stream_to_file(response, output_path, resume_pos):
                    file_size = os.path.getsize(output_path)
                    print(f"✓ Downloaded via requests: {output_path} ({_human_size(file_size)})")
                    return True
                else:
                    print("Download produced empty file")
                    return False

            except (requests.exceptions.ConnectionError,
                    requests.exceptions.ChunkedEncodingError) as e:
                print(f"Connection error: {e}")
                if attempt < self.max_retries - 1:
                    delay = self.exponential_backoff(attempt)
                    print(f"Retrying in {delay:.1f} seconds (will resume)...")
                    time.sleep(delay)
                continue
            except Exception as e:
                print(f"Requests download error: {e}")
                if attempt < self.max_retries - 1:
                    delay = self.exponential_backoff(attempt)
                    print(f"Waiting {delay:.1f} seconds...")
                    time.sleep(delay)
                continue

        return False

    def download_file(self, file_info):
        """Try multiple download methods for a single file"""
        file_id = file_info['id']
        output_path = file_info['output_path']
        expected_size = file_info.get('size')
        expected_md5 = file_info.get('md5_checksum')

        size_str = ""
        if expected_size and expected_size != 'unknown':
            try:
                size_str = f" ({_human_size(int(expected_size))})"
            except (ValueError, TypeError):
                pass

        print(f"\nDownloading: {os.path.basename(output_path)}{size_str}")

        # Check if file exists and verify integrity
        if os.path.exists(output_path):
            is_valid, message = self.verify_file_integrity(output_path, expected_md5, expected_size)

            if is_valid:
                print(f"✓ Already exists and verified: {output_path} ({message})")
                return True
            else:
                print(f"⚠ File exists but failed verification ({message}), redownloading...")
                os.remove(output_path)

        # Try no-auth methods first, API (which needs OAuth) last
        methods = [
            ("gdown", lambda fid, out: self.download_with_gdown(fid, out, expected_size)),
            ("Direct HTTP", lambda fid, out: self.download_with_requests(fid, out)),
            ("Google Drive API", lambda fid, out: self.download_with_api(fid, out)),
        ]

        for method_name, method_func in methods:
            print(f"Trying {method_name}...")
            try:
                if method_func(file_id, output_path):
                    # Verify the downloaded file
                    is_valid, message = self.verify_file_integrity(output_path, expected_md5, expected_size)
                    if is_valid:
                        print(f"✓ Download verified: {message}")
                        return True
                    else:
                        print(f"⚠ Download failed verification ({message}), trying next method...")
                        for p in (output_path, output_path + ".part"):
                            if os.path.exists(p):
                                os.remove(p)
            except Exception as e:
                print(f"  {method_name} error: {e}")

            # Clean up partial files between methods
            partial = output_path + ".part"
            if os.path.exists(partial):
                os.remove(partial)

            # Brief pause between methods
            time.sleep(2)

        print(f"✗ Failed to download: {output_path}")
        return False

    def download_from_json(self, json_file, output_dir="downloads"):
        """Download all files from the extracted JSON"""
        with open(json_file, 'r') as f:
            file_links = json.load(f)

        if not file_links:
            print("No files found in JSON!")
            return

        # Prepare download tasks
        download_tasks = []
        for file_path, file_info in file_links.items():
            output_path = os.path.join(output_dir, file_path)
            file_info['output_path'] = output_path
            download_tasks.append(file_info)

        print(f"Starting download of {len(download_tasks)} files with {self.max_workers} workers...")

        # Auth is now lazy — will be attempted only if gdown/HTTP both fail
        # and the API method is tried as a last resort.

        # Download files with limited parallelism
        successful = 0
        failed = 0

        with ThreadPoolExecutor(max_workers=self.max_workers) as executor:
            future_to_file = {executor.submit(self.download_file, task): task for task in download_tasks}

            for future in as_completed(future_to_file):
                file_task = future_to_file[future]
                try:
                    success = future.result()
                    if success:
                        successful += 1
                    else:
                        failed += 1
                except Exception as e:
                    print(f"Download thread error: {e}")
                    failed += 1

                print(f"Progress: {successful + failed}/{len(download_tasks)} ({successful} successful, {failed} failed)")

        print(f"\nDownload complete!")
        print(f"Successful: {successful}")
        print(f"Failed: {failed}")

def main():
    import argparse

    parser = argparse.ArgumentParser(description="Robust Google Drive Downloader")
    parser.add_argument("json_file", help="Path to gdrive_links.json")
    parser.add_argument("--output-dir", default="downloads", help="Download directory (default: downloads)")
    parser.add_argument("--workers", type=int, default=3, help="Number of concurrent downloads (default: 3)")
    args = parser.parse_args()

    if not os.path.exists(args.json_file):
        print(f"File not found: {args.json_file}")
        print("First run: python gdrive_link_extractor.py <folder_url>")
        sys.exit(1)

    downloader = RobustGDriveDownloader(max_workers=args.workers)
    downloader.download_from_json(args.json_file, output_dir=args.output_dir)

if __name__ == "__main__":
    main()