#!/usr/bin/env python3
"""
Robust Google Drive Downloader
Handles rate limiting, retries, and alternative download methods.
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
from urllib.parse import urlparse
from tqdm import tqdm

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

class RobustGDriveDownloader:
    def __init__(self, credentials_file='credentials.json', max_workers=3):
        self.credentials_file = credentials_file
        self.service = None
        self.max_workers = max_workers
        self.session = requests.Session()

        # Rate limiting settings
        self.base_delay = 1
        self.max_delay = 300  # 5 minutes
        self.max_retries = 10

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

    def authenticate(self):
        """Authenticate with Google Drive API"""
        SCOPES = ['https://www.googleapis.com/auth/drive.readonly']
        creds = None

        if os.path.exists('token.json'):
            creds = Credentials.from_authorized_user_file('token.json', SCOPES)

        if not creds or not creds.valid:
            if creds and creds.expired and creds.refresh_token:
                creds.refresh(Request())
            else:
                flow = InstalledAppFlow.from_client_secrets_file(
                    self.credentials_file, SCOPES)
                creds = flow.run_local_server(port=0)

            with open('token.json', 'w') as token:
                token.write(creds.to_json())

        self.service = build('drive', 'v3', credentials=creds)

    def exponential_backoff(self, attempt):
        """Calculate exponential backoff delay"""
        delay = self.base_delay * (2 ** attempt) + random.uniform(0, 1)
        return min(delay, self.max_delay)

    def download_with_api(self, file_id, output_path):
        """Download file using Google Drive API"""
        for attempt in range(self.max_retries):
            f = None
            pbar = None
            try:
                request = self.service.files().get_media(fileId=file_id)

                os.makedirs(os.path.dirname(output_path), exist_ok=True)

                f = open(output_path, 'wb')
                downloader = googleapiclient.http.MediaIoBaseDownload(f, request)
                pbar = tqdm(total=100, desc=os.path.basename(output_path), unit='%', ncols=100)
                done = False
                while done is False:
                    status, done = downloader.next_chunk()
                    if status:
                        progress = int(status.progress() * 100)
                        pbar.update(progress - pbar.n)

                pbar.close()
                pbar = None
                f.close()
                f = None
                print(f"✓ Downloaded via API: {output_path}")
                return True

            except HttpError as error:
                if pbar:
                    pbar.close()
                if f:
                    f.close()
                    f = None
                if error.resp.status == 403:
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
                return False

        return False

    def download_with_gdown(self, file_id, output_path):
        """Download file using gdown with retry logic"""
        for attempt in range(self.max_retries):
            try:
                os.makedirs(os.path.dirname(output_path), exist_ok=True)

                # Try gdown command
                cmd = ['gdown', file_id, '-O', output_path, '--no-check-certificate']
                result = subprocess.run(cmd, capture_output=True, text=True, timeout=300)

                if result.returncode == 0 and os.path.exists(output_path):
                    print(f"✓ Downloaded via gdown: {output_path}")
                    return True
                else:
                    error_msg = result.stderr.lower()
                    if 'too many users' in error_msg or 'quota exceeded' in error_msg:
                        print(f"Rate limited (gdown) - attempt {attempt + 1}/{self.max_retries}")
                        if attempt < self.max_retries - 1:
                            delay = self.exponential_backoff(attempt)
                            print(f"Waiting {delay:.1f} seconds...")
                            time.sleep(delay)
                        continue
                    else:
                        print(f"gdown failed: {result.stderr}")
                        return False

            except subprocess.TimeoutExpired:
                print(f"gdown timeout - attempt {attempt + 1}/{self.max_retries}")
                if attempt < self.max_retries - 1:
                    delay = self.exponential_backoff(attempt)
                    time.sleep(delay)
                continue
            except Exception as e:
                print(f"gdown error: {e}")
                return False

        return False

    def download_with_requests(self, file_id, output_path):
        """Download file using direct HTTP requests with session"""
        for attempt in range(self.max_retries):
            try:
                headers = {
                    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36'
                }

                # First request to get the download page
                initial_url = f"https://drive.google.com/uc?export=download&id={file_id}"
                response = self.session.get(initial_url, headers=headers, timeout=60)

                if response.status_code != 200:
                    if response.status_code == 429 or 'too many users' in response.text.lower():
                        print(f"Rate limited (requests) - attempt {attempt + 1}/{self.max_retries}")
                        if attempt < self.max_retries - 1:
                            delay = self.exponential_backoff(attempt)
                            print(f"Waiting {delay:.1f} seconds...")
                            time.sleep(delay)
                        continue
                    else:
                        print(f"HTTP error: {response.status_code}")
                        return False

                # Check if response is HTML (virus scan warning page)
                content_type = response.headers.get('content-type', '').lower()
                if 'text/html' in content_type or response.text.strip().startswith('<!DOCTYPE html>'):
                    # Parse the HTML to find the actual download URL
                    import re

                    # Extract download URL from the form action and hidden inputs
                    action_match = re.search(r'action="([^"]*)"', response.text)
                    id_match = re.search(r'name="id" value="([^"]*)"', response.text)
                    confirm_match = re.search(r'name="confirm" value="([^"]*)"', response.text)
                    uuid_match = re.search(r'name="uuid" value="([^"]*)"', response.text)

                    if action_match and id_match and confirm_match:
                        download_url = action_match.group(1)
                        params = {
                            'id': id_match.group(1),
                            'export': 'download',
                            'confirm': confirm_match.group(1)
                        }
                        if uuid_match:
                            params['uuid'] = uuid_match.group(1)

                        # Make the actual download request
                        download_response = self.session.get(download_url, params=params, headers=headers, stream=True, timeout=60)

                        if download_response.status_code == 200:
                            # Check if this is still HTML (another warning page)
                            first_chunk = next(download_response.iter_content(chunk_size=1024), b'')
                            if first_chunk.startswith(b'<!DOCTYPE html>') or first_chunk.startswith(b'<html'):
                                print(f"Still getting HTML response, skipping file")
                                return False

                            # Save the file
                            os.makedirs(os.path.dirname(output_path), exist_ok=True)
                            with open(output_path, 'wb') as f:
                                f.write(first_chunk)  # Write the first chunk we already read
                                for chunk in download_response.iter_content(chunk_size=8192):
                                    f.write(chunk)

                            if os.path.getsize(output_path) > 0:
                                print(f"✓ Downloaded via requests: {output_path}")
                                return True
                    else:
                        print(f"Could not parse download form from HTML response")
                        return False
                else:
                    # Direct download response
                    os.makedirs(os.path.dirname(output_path), exist_ok=True)
                    with open(output_path, 'wb') as f:
                        for chunk in response.iter_content(chunk_size=8192):
                            f.write(chunk)

                    if os.path.getsize(output_path) > 0:
                        print(f"✓ Downloaded via requests: {output_path}")
                        return True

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

        print(f"\nDownloading: {os.path.basename(output_path)}")

        # Check if file exists and verify integrity
        if os.path.exists(output_path):
            is_valid, message = self.verify_file_integrity(output_path, expected_md5, expected_size)

            if is_valid:
                print(f"✓ Already exists and verified: {output_path} ({message})")
                return True
            else:
                print(f"⚠ File exists but failed verification ({message}), redownloading...")
                os.remove(output_path)

        # Try different download methods in order of preference
        methods = [
            ("Google Drive API", self.download_with_api),
            ("gdown", self.download_with_gdown),
            ("Direct HTTP", self.download_with_requests)
        ]

        for method_name, method_func in methods:
            print(f"Trying {method_name}...")
            if method_func(file_id, output_path):
                # Verify the downloaded file
                is_valid, message = self.verify_file_integrity(output_path, expected_md5, expected_size)
                if is_valid:
                    print(f"✓ Download verified: {message}")
                    return True
                else:
                    print(f"⚠ Download failed verification ({message}), trying next method...")
                    if os.path.exists(output_path):
                        os.remove(output_path)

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

        # Authenticate for API downloads
        self.authenticate()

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
    if len(sys.argv) != 2:
        print("Usage: python robust_downloader.py <gdrive_links.json>")
        sys.exit(1)

    json_file = sys.argv[1]

    if not os.path.exists(json_file):
        print(f"File not found: {json_file}")
        print("First run: python gdrive_link_extractor.py <folder_url>")
        sys.exit(1)

    downloader = RobustGDriveDownloader(max_workers=1)  # Conservative parallelism
    downloader.download_from_json(json_file)

if __name__ == "__main__":
    main()