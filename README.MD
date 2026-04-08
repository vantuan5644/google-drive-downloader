# Google Drive Folder Downloader

A Google Drive dataset downloader tool that handles large-scale downloads from Google Drive folders while dealing with rate limiting and quota issues.

## Components

- **run.sh**: Interactive runner script — auto-activates the uv virtual environment and walks you through the full workflow
- **gdrive_link_extractor.py**: Uses Google Drive API to extract file metadata and generate download links from nested folders
- **robust_downloader.py**: Multi-threaded downloader with retry logic, rate limiting, and fallback methods
- **download_script.sh**: Generated bash script with gdown commands (created by link extractor)

## Prerequisites

- Python 3.10+
- [uv](https://docs.astral.sh/uv/) — fast Python package manager
- `credentials.json` from Google Cloud Console (see [Google Drive API Setup](#google-drive-api-setup) below)

## Quick Start

The easiest way to use this tool is through the interactive runner:

```bash
./run.sh
```

`run.sh` will automatically:
1. Activate (or create) the `.venv` uv virtual environment
2. Install any missing dependencies
3. Prompt you for a Google Drive folder URL, download path, and concurrency
4. Extract links and download all files

## Manual Setup (without run.sh)

```bash
# Create and activate the uv virtual environment
uv venv
source .venv/bin/activate

# Install dependencies
uv pip install -r requirements.txt

# First-time Google API setup (requires credentials.json from Google Cloud Console)
python gdrive_link_extractor.py "https://drive.google.com/drive/folders/YOUR_FOLDER_ID"

# Download with robust retry logic (recommended)
python robust_downloader.py gdrive_links.json
```

## Architecture Notes

### Authentication Flow
- Uses OAuth2 with Google Drive API
- `credentials.json` (from Google Cloud Console) + `token.json` (generated after first auth)
- Token refresh handled automatically

### Download Strategy
The robust downloader implements a multi-tier approach:
1. **Google Drive API**: Most reliable, uses authenticated requests
2. **gdown with retry**: Fallback method with exponential backoff
3. **Direct HTTP**: Last resort using session handling

### Rate Limiting Handling
- Exponential backoff: 1s → 2s → 4s → 8s → up to 5min
- Max 10 retries per file
- 2-3 concurrent downloads to avoid overwhelming the API
- Automatic method switching when quota limits hit

### File Structure Preservation
Both scripts maintain the original Google Drive folder hierarchy in the local filesystem.

## Key Configuration

- `max_workers` in robust_downloader.py controls concurrency (default: 3)
- Rate limiting delays are configurable via `base_delay` and `max_delay`
- Google Drive API scopes are read-only for security

## Google Drive API Setup

### Step 1: Create Google Cloud Project
1. Go to [Google Cloud Console](https://console.cloud.google.com/)
2. Create a new project or select existing one
3. Enable the Google Drive API:
   - Go to "APIs & Services" > "Library"
   - Search for "Google Drive API"
   - Click and enable it

### Step 2: Create Credentials
1. Go to "APIs & Services" > "Credentials"
2. Click "Create Credentials" > "OAuth client ID"
3. Choose "Desktop application"
4. Download the JSON file
5. Rename it to `credentials.json` and place it in this directory

### Step 3: First Run
- The script will open a browser for authentication
- Grant permissions to read your Google Drive
- A `token.json` file will be created for future runs

## Output Files
- `gdrive_links.json` - All file metadata and links
- `download_script.sh` - Executable script with gdown commands

## Troubleshooting

- If you get permission errors, make sure the folder is publicly accessible or you have access to it
- For private folders, ensure you're authenticated with the correct Google account
- Delete `token.json` if you need to re-authenticate
- See [download_alternatives.md](download_alternatives.md) for solutions to "Too Many Users" errors
