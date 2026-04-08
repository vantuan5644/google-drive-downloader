#!/usr/bin/env bash
#
# Google Drive Downloader - Interactive Runner
# Downloads entire Google Drive folders with retry logic and rate limiting.
#

set -euo pipefail

# ─── Colors & Symbols ────────────────────────────────────────────────────────
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
CYAN='\033[0;36m'
BOLD='\033[1m'
DIM='\033[2m'
RESET='\033[0m'

ok()   { echo -e "  ${GREEN}✔${RESET} $*"; }
warn() { echo -e "  ${YELLOW}⚠${RESET} $*"; }
err()  { echo -e "  ${RED}✖${RESET} $*"; }
info() { echo -e "  ${CYAN}ℹ${RESET} $*"; }

# ─── Script directory (so we can find the Python files) ──────────────────────
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# ─── Auto-activate uv virtual environment ────────────────────────────────────
VENV_DIR="${SCRIPT_DIR}/.venv"
if [[ -d "$VENV_DIR" ]]; then
    source "${VENV_DIR}/bin/activate"
else
    warn "No .venv found — creating one with uv..."
    if command -v uv &>/dev/null; then
        uv venv "${VENV_DIR}"
        source "${VENV_DIR}/bin/activate"
        uv pip install -r "${SCRIPT_DIR}/requirements.txt"
        ok "Virtual environment created and dependencies installed"
    else
        err "uv is not installed. Install it with: curl -LsSf https://astral.sh/uv/install.sh | sh"
        exit 1
    fi
fi

# ─── Defaults ────────────────────────────────────────────────────────────────
DEFAULT_DOWNLOAD_DIR="."
DEFAULT_WORKERS=1
JSON_FILE="${SCRIPT_DIR}/gdrive_links.json"

# ─── Banner ──────────────────────────────────────────────────────────────────
show_banner() {
    echo ""
    echo -e "${BOLD}${CYAN}╔══════════════════════════════════════════════════╗${RESET}"
    echo -e "${BOLD}${CYAN}║        Google Drive Folder Downloader            ║${RESET}"
    echo -e "${BOLD}${CYAN}╚══════════════════════════════════════════════════╝${RESET}"
    echo ""
}

# ─── Preflight Checks ───────────────────────────────────────────────────────
check_prerequisites() {
    local missing=0

    echo -e "${BOLD}Checking prerequisites...${RESET}"
    echo ""

    # Python 3
    if command -v python3 &>/dev/null; then
        ok "Python 3 found: $(python3 --version 2>&1)"
    else
        err "Python 3 is not installed"
        missing=1
    fi

    # pip packages
    local packages=("googleapiclient" "google.auth" "gdown" "tqdm")
    local pip_names=("google-api-python-client" "google-auth-oauthlib" "gdown" "tqdm")
    for i in "${!packages[@]}"; do
        if python3 -c "import ${packages[$i]}" 2>/dev/null; then
            ok "${pip_names[$i]} installed"
        else
            warn "${pip_names[$i]} not found — will attempt to install"
        fi
    done

    # credentials.json — optional for single shared files (gdown/HTTP work without it)
    if [[ -f "${SCRIPT_DIR}/credentials.json" ]]; then
        ok "credentials.json found"
    else
        warn "credentials.json not found — OAuth disabled"
        info "Single shared files will still download via gdown/HTTP."
        info "For folder downloads, create credentials.json:"
        info "  1. Go to https://console.cloud.google.com/"
        info "  2. Enable the Google Drive API"
        info "  3. Create OAuth 2.0 credentials (Desktop application)"
        info "  4. Download the JSON and save as ${SCRIPT_DIR}/credentials.json"
        echo ""
    fi

    # Required Python scripts
    for script in gdrive_link_extractor.py robust_downloader.py; do
        if [[ -f "${SCRIPT_DIR}/${script}" ]]; then
            ok "${script} found"
        else
            err "${script} not found in ${SCRIPT_DIR}"
            missing=1
        fi
    done

    echo ""
    if [[ $missing -eq 1 ]]; then
        err "Some prerequisites are missing. Please fix the issues above and try again."
        exit 1
    fi
}

# ─── Install missing packages ───────────────────────────────────────────────
install_dependencies() {
    echo -e "${BOLD}Installing Python dependencies...${RESET}"
    if command -v uv &>/dev/null; then
        uv pip install -q -r "${SCRIPT_DIR}/requirements.txt" 2>/dev/null && \
            ok "Dependencies installed" || \
            warn "Some dependencies may have failed — continuing anyway"
    else
        pip install -q -r "${SCRIPT_DIR}/requirements.txt" 2>/dev/null && \
            ok "Dependencies installed" || \
            warn "Some dependencies may have failed — continuing anyway"
    fi
    echo ""
}

# ─── Prompt helpers ──────────────────────────────────────────────────────────
prompt_gdrive_link() {
    local link=""
    while true; do
        echo -e "${BOLD}Enter the Google Drive folder or file URL:${RESET}"
        echo -e "${DIM}  Folder: https://drive.google.com/drive/folders/1ABC123...${RESET}"
        echo -e "${DIM}  File:   https://drive.google.com/file/d/1ABC123.../view${RESET}"
        echo ""
        read -rp "  URL: " link

        if [[ -z "$link" ]]; then
            warn "URL cannot be empty. Please try again."
            echo ""
            continue
        fi

        # Validate: folder URL, file URL, or id= parameter
        if [[ "$link" =~ drive\.google\.com.*folders/[a-zA-Z0-9_-]+ ]] || \
           [[ "$link" =~ drive\.google\.com.*id=[a-zA-Z0-9_-]+ ]] || \
           [[ "$link" =~ drive\.google\.com.*/file/d/[a-zA-Z0-9_-]+ ]]; then
            ok "URL looks valid"
            echo ""
            GDRIVE_URL="$link"
            return
        else
            warn "That doesn't look like a valid Google Drive URL."
            info "Make sure it contains 'drive.google.com' and a folder or file ID."
            echo ""
        fi
    done
}

prompt_download_path() {
    echo -e "${BOLD}Enter download directory ${DIM}[default: ${DEFAULT_DOWNLOAD_DIR}]${RESET}${BOLD}:${RESET}"
    read -rp "  Path: " user_path

    if [[ -z "$user_path" ]]; then
        DOWNLOAD_DIR="$DEFAULT_DOWNLOAD_DIR"
    else
        DOWNLOAD_DIR="$user_path"
    fi

    # Expand ~ if present
    DOWNLOAD_DIR="${DOWNLOAD_DIR/#\~/$HOME}"

    ok "Download directory: ${DOWNLOAD_DIR}"
    echo ""
}

prompt_workers() {
    echo -e "${BOLD}Number of concurrent downloads ${DIM}[default: ${DEFAULT_WORKERS}]${RESET}${BOLD}:${RESET}"
    read -rp "  Workers: " user_workers

    if [[ -z "$user_workers" ]]; then
        NUM_WORKERS="$DEFAULT_WORKERS"
    elif [[ "$user_workers" =~ ^[0-9]+$ ]] && (( user_workers >= 1 && user_workers <= 10 )); then
        NUM_WORKERS="$user_workers"
    else
        warn "Invalid value. Using default (${DEFAULT_WORKERS})."
        NUM_WORKERS="$DEFAULT_WORKERS"
    fi

    ok "Concurrent downloads: ${NUM_WORKERS}"
    echo ""
}

# ─── Confirmation ────────────────────────────────────────────────────────────
confirm_and_run() {
    echo -e "${BOLD}${CYAN}─── Summary ───────────────────────────────────────${RESET}"
    echo -e "  Google Drive URL : ${GDRIVE_URL}"
    echo -e "  Download to      : ${DOWNLOAD_DIR}"
    echo -e "  Workers          : ${NUM_WORKERS}"
    echo -e "${CYAN}───────────────────────────────────────────────────${RESET}"
    echo ""

    read -rp "  Proceed? [Y/n]: " confirm
    confirm="${confirm:-Y}"

    if [[ ! "$confirm" =~ ^[Yy]$ ]]; then
        info "Aborted."
        exit 0
    fi
    echo ""
}

# ─── Step 1: Extract links ──────────────────────────────────────────────────
extract_links() {
    echo -e "${BOLD}${CYAN}[Step 1/2]${RESET}${BOLD} Extracting file links from Google Drive...${RESET}"
    echo ""

    python3 "${SCRIPT_DIR}/gdrive_link_extractor.py" "$GDRIVE_URL"
    local exit_code=$?

    if [[ $exit_code -ne 0 ]]; then
        err "Link extraction failed (exit code: ${exit_code})"
        exit 1
    fi

    if [[ ! -f "$JSON_FILE" ]]; then
        err "Expected ${JSON_FILE} was not created."
        exit 1
    fi

    local file_count
    file_count=$(python3 -c "import json; print(len(json.load(open('${JSON_FILE}'))))" 2>/dev/null || echo "?")
    ok "Extracted ${file_count} file(s)"
    echo ""
}

# ─── Step 2: Download files ─────────────────────────────────────────────────
download_files() {
    echo -e "${BOLD}${CYAN}[Step 2/2]${RESET}${BOLD} Downloading files...${RESET}"
    echo ""

    mkdir -p "$DOWNLOAD_DIR"

    python3 "${SCRIPT_DIR}/robust_downloader.py" "$JSON_FILE" --output-dir "$DOWNLOAD_DIR" --workers "$NUM_WORKERS"
    local exit_code=$?

    echo ""
    if [[ $exit_code -eq 0 ]]; then
        ok "Download complete! Files saved to: ${DOWNLOAD_DIR}"
    else
        warn "Download finished with errors (exit code: ${exit_code})"
        info "You can re-run this script to retry failed downloads."
    fi
}

# ─── Main ────────────────────────────────────────────────────────────────────
main() {
    show_banner
    check_prerequisites
    install_dependencies

    prompt_gdrive_link
    prompt_download_path
    prompt_workers
    confirm_and_run

    extract_links
    download_files

    echo ""
    echo -e "${GREEN}${BOLD}Done!${RESET}"
    echo ""
}

main "$@"
