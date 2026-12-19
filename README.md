# Home Printer (`printer_web`)

Simple wireless printing for your **HP LaserJet M1005** (or any USB printer) from any phone on your Wi-Fi—plus an optional **Telegram Bot** (no AI API required).

## Features
- **Very simple Web UI** designed for anyone to use on a phone (large buttons, big text, 1-tap file/photo or text printing, `- / +` copies counter).
- **Optional Telegram Bot**: Send a PDF, photo, or text message to your private Telegram bot and it prints automatically.
- **Cross-platform**: Works on **Windows** (with SumatraPDF) and **macOS / Linux** (`lp`).

---

## Setup on Windows (Host Laptop connected to HP M1005)

1. **Install Python 3.9+** (check "Add Python to PATH" during install).
2. **Download SumatraPDF (for silent PDF printing)**:
   - Download the portable 64-bit `SumatraPDF.exe` from [sumatrapdfreader.org](https://www.sumatrapdfreader.org/download-free-pdf-viewer) and place `SumatraPDF.exe` inside this `printer_web` folder (or install SumatraPDF normally).
3. **Install dependencies**:
   ```cmd
   cd printer_web
   python -m venv .venv
   .venv\Scripts\activate
   pip install -r requirements.txt
   ```
4. **Configure `.env`**:
   ```cmd
   copy .env.example .env
   ```
   - Leave `PRINTER_NAME=` empty if HP M1005 is your Windows default printer, or set `PRINTER_NAME=HP LaserJet M1005` (exact name from Windows Printers).
   - *(Optional)* For the Telegram bot:
     1. Message `@BotFather` on Telegram $\rightarrow$ `/newbot` $\rightarrow$ copy the token into `TELEGRAM_BOT_TOKEN=`.
     2. Message `@userinfobot` (or send `/start` to your bot) to get your numeric User ID and set `ALLOWED_TELEGRAM_USER_IDS=123456789` (comma-separated for family members).
5. **Run**:
   ```cmd
   python app.py
   ```
   - Look at the terminal for the URL, e.g. `http://192.168.1.50:8000`.
   - Open that URL on your parents' phone browser and tap **Add to Home Screen** so it looks like a normal app!
   - *Windows Firewall note:* The first time you run `python app.py`, click **Allow access** on Private networks if Windows Defender Firewall asks.

---

## Testing on macOS (Optional)
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
# Optional: set DRY_RUN=true in .env to test without printing paper
python app.py
```
