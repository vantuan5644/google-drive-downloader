#!/usr/bin/env python3
"""
Google Drive Link Extractor using Google Drive API
Extracts all file links from a nested Google Drive folder while preserving directory structure.
For single shared files, works without OAuth by scraping metadata via HTTP.
"""

import os
import sys
import json
import re
import shutil
from datetime import datetime
from pathlib import Path

import requests as _requests  # for no-auth single-file metadata

try:
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow
    from googleapiclient.discovery import build
    from googleapiclient.errors import HttpError
    HAS_GOOGLE_API = True
except ImportError:
    HAS_GOOGLE_API = False

# Resolve credentials/token paths relative to this script's directory,
# so the tool works regardless of the caller's working directory.
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
CREDENTIALS_FILE = os.path.join(SCRIPT_DIR, 'credentials.json')
TOKEN_FILE = os.path.join(SCRIPT_DIR, 'token.json')

# If modifying these scopes, delete the file token.json.
SCOPES = ['https://www.googleapis.com/auth/drive.readonly']

class GDriveLinkExtractor:
    def __init__(self, base_url):
        self.base_url = base_url
        self.service = None
        self.file_links = {}
        self.folder_structure = {}
        self.is_single_file = False

    def extract_id(self, url):
        """Extract file or folder ID from Google Drive URL.
        Returns (id, is_file) tuple."""
        # Check for single file URL first (/file/d/ID)
        file_match = re.search(r'/file/d/([a-zA-Z0-9-_]+)', url)
        if file_match:
            return file_match.group(1), True

        # Folder patterns
        folder_patterns = [
            r'/folders/([a-zA-Z0-9-_]+)',
            r'id=([a-zA-Z0-9-_]+)',
            r'/drive/folders/([a-zA-Z0-9-_]+)'
        ]
        for pattern in folder_patterns:
            match = re.search(pattern, url)
            if match:
                return match.group(1), False

        return None, False

    def extract_folder_id(self, url):
        """Extract folder ID from Google Drive URL (legacy, for compatibility)"""
        item_id, _ = self.extract_id(url)
        return item_id
    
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
        """Authenticate with Google Drive API"""
        creds = None
        
        # The file token.json stores the user's access and refresh tokens.
        if os.path.exists(TOKEN_FILE):
            creds = Credentials.from_authorized_user_file(TOKEN_FILE, SCOPES)
        
        # If there are no (valid) credentials available, let the user log in.
        if not creds or not creds.valid:
            if creds and creds.expired and creds.refresh_token:
                creds.refresh(Request())
            else:
                if not os.path.exists(CREDENTIALS_FILE):
                    print(f"Error: credentials.json not found at {CREDENTIALS_FILE}")
                    print("Please follow the setup instructions to create credentials.json")
                    sys.exit(1)

                creds = self._manual_auth_flow(CREDENTIALS_FILE, SCOPES)
            
            # Save the credentials for the next run
            with open(TOKEN_FILE, 'w') as token:
                token.write(creds.to_json())
        
        self.service = build('drive', 'v3', credentials=creds)
    
    def get_folder_contents(self, folder_id, folder_path=""):
        """Recursively get all files and folders from a Google Drive folder"""
        try:
            # Get all items in the folder
            query = f"'{folder_id}' in parents and trashed=false"
            results = self.service.files().list(
                q=query,
                fields="nextPageToken, files(id, name, mimeType, size, webViewLink, webContentLink, md5Checksum, sha1Checksum, sha256Checksum)",
                pageSize=1000
            ).execute()
            
            items = results.get('files', [])
            
            if not items:
                print(f"No files found in folder: {folder_path}")
                return
            
            print(f"Found {len(items)} items in folder: {folder_path or 'root'}")
            
            for item in items:
                item_name = item['name']
                item_id = item['id']
                mime_type = item['mimeType']
                
                full_path = os.path.join(folder_path, item_name) if folder_path else item_name
                
                if mime_type == 'application/vnd.google-apps.folder':
                    # It's a folder, recurse into it
                    print(f"Processing subfolder: {full_path}")
                    self.get_folder_contents(item_id, full_path)
                else:
                    # It's a file
                    self.file_links[full_path] = {
                        'id': item_id,
                        'name': item_name,
                        'mime_type': mime_type,
                        'size': item.get('size', 'unknown'),
                        'view_url': item.get('webViewLink', ''),
                        'download_url': item.get('webContentLink', ''),
                        'path': folder_path,
                        'gdown_url': f"https://drive.google.com/uc?id={item_id}",
                        'md5_checksum': item.get('md5Checksum'),
                        'sha1_checksum': item.get('sha1Checksum'),
                        'sha256_checksum': item.get('sha256Checksum')
                    }
                    
        except HttpError as error:
            print(f"An error occurred: {error}")
    
    def get_single_file_via_api(self, file_id):
        """Get metadata for a single Google Drive file using the API (requires auth)."""
        try:
            item = self.service.files().get(
                fileId=file_id,
                fields="id, name, mimeType, size, webViewLink, webContentLink, md5Checksum, sha1Checksum, sha256Checksum"
            ).execute()

            item_name = item['name']
            self.file_links[item_name] = {
                'id': item['id'],
                'name': item_name,
                'mime_type': item.get('mimeType', 'unknown'),
                'size': item.get('size', 'unknown'),
                'view_url': item.get('webViewLink', ''),
                'download_url': item.get('webContentLink', ''),
                'path': '',
                'gdown_url': f"https://drive.google.com/uc?id={item['id']}",
                'md5_checksum': item.get('md5Checksum'),
                'sha1_checksum': item.get('sha1Checksum'),
                'sha256_checksum': item.get('sha256Checksum')
            }
            size_str = item.get('size', 'unknown')
            if size_str != 'unknown':
                size_mb = int(size_str) / (1024 * 1024)
                print(f"Found file: {item_name} ({size_mb:.1f} MB)")
            else:
                print(f"Found file: {item_name}")
            return True

        except Exception as error:
            print(f"API metadata fetch failed: {error}")
            return False

    def get_single_file_no_auth(self, file_id):
        """Get metadata for a shared/public file WITHOUT OAuth.
        Scrapes the file name from the Google Drive HTML page."""
        print("Fetching file info without OAuth (shared/public file)...")
        url = f"https://drive.google.com/file/d/{file_id}/view"
        try:
            resp = _requests.get(url, timeout=15, headers={
                'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
                              'AppleWebKit/537.36 (KHTML, like Gecko) '
                              'Chrome/120.0.0.0 Safari/537.36'
            })
            # Try to extract the filename from the HTML <title> tag
            # Google Drive pages have: <title>FILENAME - Google Drive</title>
            title_match = re.search(r'<title>(.+?)\s*-\s*Google Drive</title>', resp.text)
            if title_match:
                item_name = title_match.group(1).strip()
            else:
                item_name = f"gdrive_{file_id}"
                print(f"  Could not determine filename, using: {item_name}")

        except Exception as e:
            print(f"  Could not fetch file page: {e}")
            item_name = f"gdrive_{file_id}"

        self.file_links[item_name] = {
            'id': file_id,
            'name': item_name,
            'mime_type': 'unknown',
            'size': 'unknown',
            'view_url': f"https://drive.google.com/file/d/{file_id}/view",
            'download_url': '',
            'path': '',
            'gdown_url': f"https://drive.google.com/uc?id={file_id}",
            'md5_checksum': None,
            'sha1_checksum': None,
            'sha256_checksum': None,
        }
        print(f"Found file: {item_name}")
        return True

    def _has_valid_credentials(self):
        """Check if we have valid OAuth credentials without prompting."""
        if not HAS_GOOGLE_API:
            return False
        if not os.path.exists(CREDENTIALS_FILE):
            return False
        # Check for existing valid token
        if os.path.exists(TOKEN_FILE):
            try:
                creds = Credentials.from_authorized_user_file(TOKEN_FILE, SCOPES)
                if creds and creds.valid:
                    return True
                if creds and creds.expired and creds.refresh_token:
                    creds.refresh(Request())
                    with open(TOKEN_FILE, 'w') as token:
                        token.write(creds.to_json())
                    return True
            except Exception:
                pass
        return False

    def extract_all_links(self):
        """Extract all file links from the base folder or single file.
        For single shared files, skips OAuth entirely when possible."""
        item_id, is_file = self.extract_id(self.base_url)
        if not item_id:
            raise ValueError("Could not extract file or folder ID from the provided URL")

        self.is_single_file = is_file

        if is_file:
            print(f"Extracting metadata for single file ID: {item_id}")
            # For single files: try API if we already have a valid token,
            # otherwise fall back to no-auth scraping (works for shared files)
            if self._has_valid_credentials():
                self.authenticate()
                if not self.get_single_file_via_api(item_id):
                    self.get_single_file_no_auth(item_id)
            else:
                self.get_single_file_no_auth(item_id)
        else:
            # Folders always need the API
            if not HAS_GOOGLE_API:
                print("Error: Google API client not installed.")
                print("Install with: pip install google-api-python-client google-auth-httplib2 google-auth-oauthlib")
                sys.exit(1)
            print(f"Extracting links from folder ID: {item_id}")
            self.authenticate()
            self.get_folder_contents(item_id)

        return self.file_links
    
    def save_to_json(self, output_file=None):
        """Save extracted links to JSON file in SCRIPT_DIR and a timestamped copy in history/"""
        if output_file is None:
            output_file = os.path.join(SCRIPT_DIR, "gdrive_links.json")

        with open(output_file, 'w', encoding='utf-8') as f:
            json.dump(self.file_links, f, indent=2, ensure_ascii=False)
        print(f"Links saved to {output_file}")

        # Save a timestamped copy to history/
        history_dir = os.path.join(SCRIPT_DIR, "history")
        os.makedirs(history_dir, exist_ok=True)
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        history_file = os.path.join(history_dir, f"gdrive_links_{timestamp}.json")
        shutil.copy2(output_file, history_file)
        print(f"History copy saved to {history_file}")
    
    def generate_download_script(self, output_file=None):
        """Generate a shell script with gdown commands"""
        if output_file is None:
            output_file = os.path.join(SCRIPT_DIR, "download_script.sh")

        with open(output_file, 'w') as f:
            f.write("#!/bin/bash\n")
            f.write("# Auto-generated download script for Google Drive files\n\n")
            
            for file_path, file_info in self.file_links.items():
                # Create directory structure
                dir_path = os.path.dirname(file_path)
                if dir_path:
                    f.write(f'mkdir -p "{dir_path}"\n')
                
                # Download file
                file_id = file_info['id']
                f.write(f'gdown {file_id} -O "{file_path}"\n')
            
            f.write("\necho 'Download complete!'\n")
        
        # Make script executable
        os.chmod(output_file, 0o755)
        print(f"Download script saved to {output_file}")
    
    def print_summary(self):
        """Print summary of extracted files"""
        print(f"\nExtracted {len(self.file_links)} files:")
        for path, info in self.file_links.items():
            print(f"  {path}")

def main():
    if len(sys.argv) != 2:
        print("Usage: python gdrive_link_extractor.py <google_drive_url>")
        print("Examples:")
        print("  Folder: python gdrive_link_extractor.py 'https://drive.google.com/drive/folders/1ABC123...'")
        print("  File:   python gdrive_link_extractor.py 'https://drive.google.com/file/d/1ABC123.../view'")
        sys.exit(1)
    
    folder_url = sys.argv[1]
    
    try:
        extractor = GDriveLinkExtractor(folder_url)
        extractor.extract_all_links()
        extractor.save_to_json()
        extractor.generate_download_script()
        extractor.print_summary()
        
    except Exception as e:
        print(f"Error: {str(e)}")
        sys.exit(1)

if __name__ == "__main__":
    main()