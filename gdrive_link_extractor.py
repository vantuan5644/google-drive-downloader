#!/usr/bin/env python3
"""
Google Drive Link Extractor using Google Drive API
Extracts all file links from a nested Google Drive folder while preserving directory structure.
"""

import os
import sys
import json
import re
from pathlib import Path

try:
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow
    from googleapiclient.discovery import build
    from googleapiclient.errors import HttpError
except ImportError:
    print("Error: Google API client not installed.")
    print("Install with: pip install google-api-python-client google-auth-httplib2 google-auth-oauthlib")
    sys.exit(1)

# If modifying these scopes, delete the file token.json.
SCOPES = ['https://www.googleapis.com/auth/drive.readonly']

class GDriveLinkExtractor:
    def __init__(self, base_url):
        self.base_url = base_url
        self.service = None
        self.file_links = {}
        self.folder_structure = {}
        
    def extract_folder_id(self, url):
        """Extract folder ID from Google Drive URL"""
        patterns = [
            r'/folders/([a-zA-Z0-9-_]+)',
            r'id=([a-zA-Z0-9-_]+)',
            r'/drive/folders/([a-zA-Z0-9-_]+)'
        ]
        
        for pattern in patterns:
            match = re.search(pattern, url)
            if match:
                return match.group(1)
        return None
    
    def authenticate(self):
        """Authenticate with Google Drive API"""
        creds = None
        
        # The file token.json stores the user's access and refresh tokens.
        if os.path.exists('token.json'):
            creds = Credentials.from_authorized_user_file('token.json', SCOPES)
        
        # If there are no (valid) credentials available, let the user log in.
        if not creds or not creds.valid:
            if creds and creds.expired and creds.refresh_token:
                creds.refresh(Request())
            else:
                if not os.path.exists('credentials.json'):
                    print("Error: credentials.json not found!")
                    print("Please follow the setup instructions to create credentials.json")
                    sys.exit(1)
                    
                flow = InstalledAppFlow.from_client_secrets_file(
                    'credentials.json', SCOPES)
                creds = flow.run_local_server(port=0)
            
            # Save the credentials for the next run
            with open('token.json', 'w') as token:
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
    
    def extract_all_links(self):
        """Extract all file links from the base folder"""
        folder_id = self.extract_folder_id(self.base_url)
        if not folder_id:
            raise ValueError("Could not extract folder ID from the provided URL")
        
        print(f"Extracting links from folder ID: {folder_id}")
        
        # Authenticate with Google Drive API
        self.authenticate()
        
        # Get folder contents recursively
        self.get_folder_contents(folder_id)
        return self.file_links
    
    def save_to_json(self, output_file="gdrive_links.json"):
        """Save extracted links to JSON file"""
        with open(output_file, 'w', encoding='utf-8') as f:
            json.dump(self.file_links, f, indent=2, ensure_ascii=False)
        print(f"Links saved to {output_file}")
    
    def generate_download_script(self, output_file="download_script.sh"):
        """Generate a shell script with gdown commands"""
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
        print("Usage: python gdrive_link_extractor.py <google_drive_folder_url>")
        print("Example: python gdrive_link_extractor.py 'https://drive.google.com/drive/folders/1ABC123...'")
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