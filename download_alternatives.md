# Solutions for "Too Many Users" Google Drive Error

## Quick Solutions

### 1. Use the Interactive Runner (Recommended)
```bash
./run.sh
```
This activates the uv virtual environment, extracts links, and downloads with full retry logic — all in one command.

### 2. Use the Robust Downloader Manually
```bash
source .venv/bin/activate

# First extract links
python gdrive_link_extractor.py "your_folder_url"

# Then download with retry logic
python robust_downloader.py gdrive_links.json
```

### 3. Manual gdown with Delays
```bash
source .venv/bin/activate

# Add delays between downloads
for file_id in $(cat file_ids.txt); do
    gdown $file_id
    sleep 30  # Wait 30 seconds between downloads
done
```

### 4. Alternative Download URLs
Try these URL formats for each file ID:
- `https://drive.google.com/uc?export=download&id=FILE_ID&confirm=t`
- `https://drive.google.com/uc?id=FILE_ID&export=download`
- Use `wget` or `curl` instead of gdown

## The Robust Downloader Features

- **Multiple Download Methods:**
  - Google Drive API (most reliable)
  - gdown with retry logic
  - Direct HTTP requests with session handling

- **Smart Rate Limiting:**
  - Exponential backoff (1s → 2s → 4s → 8s → up to 5min)
  - Automatic retry up to 10 times
  - Limited parallel downloads (2-3 concurrent)

- **Error Handling:**
  - Detects rate limiting errors
  - Switches between download methods
  - Resumes interrupted downloads
  - Preserves directory structure

## Usage Examples

```bash
# Recommended: use the interactive runner
./run.sh

# Or manually with conservative settings (2 workers, more delays)
source .venv/bin/activate
python robust_downloader.py gdrive_links.json

# For very large datasets, modify max_workers=1 in the script
```

## Additional Tips

1. **Wait and Retry:** Sometimes waiting 15-30 minutes helps
2. **Use VPN:** Different IP address may have different quotas
3. **Split Downloads:** Download smaller batches over time
4. **Use Google Colab:** Google's own infrastructure may have higher limits
5. **API Key Approach:** Use your own Google Cloud project for higher quotas

## If Still Failing

The quota limit is per file, not per user. Popular files hit this limit frequently. Consider:
- Asking the owner to copy files to a new folder
- Using Google Takeout if you own the files
- Downloading during off-peak hours (late night/early morning)
