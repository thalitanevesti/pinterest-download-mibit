import os
import re
import threading
import queue
from pathlib import Path
from urllib.parse import urlparse, urlunparse
import tempfile

import tkinter as tk
from tkinter import ttk, filedialog, messagebox

try:
    from playwright.sync_api import sync_playwright
except Exception:
    sync_playwright = None

try:
    import yt_dlp
except Exception:
    yt_dlp = None

APP_NAME = "Mibit Pinterest Downloader"
DEFAULT_DOWNLOAD_DIR = str(Path.home() / "Downloads" / "Pinterest_Mibit")
PROFILE_DIR = str(Path.home() / ".mibit_pinterest_profile")
COOKIE_FILE = str(Path.home() / ".mibit_pinterest_cookies.txt")


def normalize_url(url: str) -> str:
    url = (url or "").strip()
    if not url:
        return ""
    if url.startswith("/"):
        url = "https://www.pinterest.com" + url
    try:
        parsed = urlparse(url)
        if not parsed.scheme:
            url = "https://" + url
            parsed = urlparse(url)
        # Em links diretos de vídeo do pinimg, a query pode ser necessária.
        if "pinimg.com" in parsed.netloc:
            return urlunparse(parsed._replace(fragment=""))
        parsed = parsed._replace(query="", fragment="")
        return urlunparse(parsed)
    except Exception:
        return url


def write_netscape_cookies(cookies, cookie_file: str):
    """Grava cookies do navegador aberto para o yt-dlp conseguir baixar pins logados."""
    lines = [
        "# Netscape HTTP Cookie File",
        "# Gerado pelo Mibit Pinterest Downloader",
    ]
    for c in cookies or []:
        domain = c.get("domain", "")
        if not domain:
            continue
        include_subdomains = "TRUE" if domain.startswith(".") else "FALSE"
        path = c.get("path", "/")
        secure = "TRUE" if c.get("secure") else "FALSE"
        expires = str(int(c.get("expires") or 0))
        name = c.get("name", "")
        value = c.get("value", "")
        lines.append("\t".join([domain, include_subdomains, path, secure, expires, name, value]))
    Path(cookie_file).write_text("\n".join(lines), encoding="utf-8")

def looks_like_pinterest_media(url: str) -> bool:
    url = normalize_url(url)
    return bool(
        re.search(r"pinterest\.[a-z.]+/pin/", url)
        or "pinimg.com/videos" in url
        or re.search(r"\.mp4($|\?)", url)
    )


class App:
    def __init__(self, root):
        self.root = root
        self.root.title(APP_NAME)
        self.root.geometry("1040x680")
        self.root.minsize(900, 580)

        self.context = None
        self.page = None
        self.playwright = None
        self.log_queue = queue.Queue()
        self.items = []
        self.download_dir = tk.StringVar(value=DEFAULT_DOWNLOAD_DIR)
        self.status = tk.StringVar(value="Pronto")

        self.build_ui()
        self.root.after(150, self.drain_logs)

    def build_ui(self):
        self.root.configure(bg="#0f1115")
        style = ttk.Style()
        style.theme_use("clam")
        style.configure("TFrame", background="#0f1115")
        style.configure("Card.TFrame", background="#171a21")
        style.configure("TLabel", background="#0f1115", foreground="#f2f4f8", font=("Segoe UI", 10))
        style.configure("Title.TLabel", background="#0f1115", foreground="#ffffff", font=("Segoe UI", 18, "bold"))
        style.configure("Muted.TLabel", background="#0f1115", foreground="#aab2c0", font=("Segoe UI", 9))
        style.configure("TButton", font=("Segoe UI", 10, "bold"), padding=8)
        style.configure("TEntry", padding=7)

        header = ttk.Frame(self.root, padding=18)
        header.pack(fill="x")
        ttk.Label(header, text="Mibit Pinterest Downloader", style="Title.TLabel").pack(anchor="w")
        ttk.Label(
            header,
            text="Abra o Pinterest pelo programa, clique em 'Colocar caixinhas', marque os vídeos/cards na própria página e baixe tudo em lote.",
            style="Muted.TLabel",
        ).pack(anchor="w", pady=(4, 0))

        controls = ttk.Frame(self.root, padding=(18, 0, 18, 12))
        controls.pack(fill="x")
        ttk.Button(controls, text="1. Abrir Pinterest", command=self.open_pinterest).pack(side="left", padx=(0, 8))
        ttk.Button(controls, text="2. Colocar caixinhas na página", command=self.inject_checkboxes).pack(side="left", padx=(0, 8))
        ttk.Button(controls, text="3. Pegar marcados", command=self.import_checked).pack(side="left", padx=(0, 8))
        ttk.Button(controls, text="4. Baixar marcados", command=self.download_all_items).pack(side="left", padx=(0, 8))
        ttk.Button(controls, text="Limpar lista", command=self.clear_list).pack(side="left", padx=(0, 8))

        path_frame = ttk.Frame(self.root, padding=(18, 0, 18, 12))
        path_frame.pack(fill="x")
        ttk.Label(path_frame, text="Salvar em:").pack(side="left", padx=(0, 8))
        ttk.Entry(path_frame, textvariable=self.download_dir).pack(side="left", fill="x", expand=True, padx=(0, 8))
        ttk.Button(path_frame, text="Escolher pasta", command=self.choose_folder).pack(side="left")

        main = ttk.Frame(self.root, padding=(18, 0, 18, 12))
        main.pack(fill="both", expand=True)

        list_card = ttk.Frame(main, style="Card.TFrame", padding=12)
        list_card.pack(side="left", fill="both", expand=True, padx=(0, 12))
        ttk.Label(
            list_card,
            text="Vídeos/cards que você marcou na página",
            background="#171a21",
            foreground="#ffffff",
            font=("Segoe UI", 11, "bold"),
        ).pack(anchor="w")

        self.listbox = tk.Listbox(
            list_card,
            selectmode=tk.EXTENDED,
            bg="#0f1115",
            fg="#f2f4f8",
            selectbackground="#2f6df6",
            selectforeground="#ffffff",
            relief="flat",
            highlightthickness=0,
            font=("Consolas", 10),
        )
        self.listbox.pack(fill="both", expand=True, pady=(10, 0))

        log_card = ttk.Frame(main, style="Card.TFrame", padding=12)
        log_card.pack(side="right", fill="both", expand=True)
        ttk.Label(log_card, text="Progresso", background="#171a21", foreground="#ffffff", font=("Segoe UI", 11, "bold")).pack(anchor="w")
        self.log = tk.Text(
            log_card,
            bg="#0f1115",
            fg="#d8dee9",
            relief="flat",
            highlightthickness=0,
            wrap="word",
            font=("Consolas", 9),
        )
        self.log.pack(fill="both", expand=True, pady=(10, 0))

        footer = ttk.Frame(self.root, padding=(18, 0, 18, 16))
        footer.pack(fill="x")
        ttk.Label(footer, textvariable=self.status, style="Muted.TLabel").pack(anchor="w")

    def log_msg(self, msg):
        self.log_queue.put(msg)

    def drain_logs(self):
        while not self.log_queue.empty():
            msg = self.log_queue.get_nowait()
            self.log.insert("end", msg + "\n")
            self.log.see("end")
        self.root.after(150, self.drain_logs)

    def choose_folder(self):
        folder = filedialog.askdirectory(initialdir=self.download_dir.get() or str(Path.home()))
        if folder:
            self.download_dir.set(folder)

    def open_pinterest(self):
        if sync_playwright is None:
            messagebox.showerror("Dependência faltando", "Instale as dependências rodando: instalar.bat")
            return
        try:
            self.status.set("Abrindo navegador...")
            if self.playwright is None:
                self.playwright = sync_playwright().start()
            if self.context is None:
                self.context = self.playwright.chromium.launch_persistent_context(
                    PROFILE_DIR,
                    headless=False,
                    viewport={"width": 1366, "height": 850},
                    args=["--disable-blink-features=AutomationControlled"],
                )
                self.page = self.context.pages[0] if self.context.pages else self.context.new_page()
            self.page.goto("https://www.pinterest.com/", wait_until="domcontentloaded", timeout=60000)
            self.log_msg("Pinterest aberto. Faça login, pesquise normalmente e depois clique em 'Colocar caixinhas na página'.")
            self.status.set("Pinterest aberto")
        except Exception as e:
            self.log_msg(f"Erro ao abrir Pinterest: {e}")
            self.status.set("Erro")

    def inject_checkboxes(self):
        if not self.page:
            messagebox.showinfo("Abra primeiro", "Clique em 'Abrir Pinterest' antes.")
            return
        try:
            self.status.set("Colocando caixinhas...")
            count = self.page.evaluate(
                r"""
                () => {
                    if (!document.getElementById('mibit-checkbox-style')) {
                        const style = document.createElement('style');
                        style.id = 'mibit-checkbox-style';
                        style.textContent = `
                            .mibit-pin-wrap { outline: 3px solid transparent !important; border-radius: 16px !important; }
                            .mibit-pin-wrap.mibit-selected { outline-color: #00E5A8 !important; }
                            .mibit-check {
                                position: absolute !important;
                                top: 10px !important;
                                left: 10px !important;
                                z-index: 999999 !important;
                                width: 30px !important;
                                height: 30px !important;
                                accent-color: #00E5A8 !important;
                                cursor: pointer !important;
                                box-shadow: 0 4px 14px rgba(0,0,0,.35) !important;
                            }
                            .mibit-badge {
                                position: absolute !important;
                                top: 10px !important;
                                left: 48px !important;
                                z-index: 999998 !important;
                                background: rgba(15,17,21,.88) !important;
                                color: white !important;
                                border-radius: 999px !important;
                                padding: 6px 10px !important;
                                font: 700 12px Arial !important;
                                pointer-events: none !important;
                            }
                        `;
                        document.head.appendChild(style);
                    }

                    const getUrl = (node) => {
                        const a = node.closest?.('a[href]') || node.querySelector?.('a[href]');
                        if (a && (a.href.includes('/pin/') || a.href.includes('pin.it/'))) return a.href;
                        const v = node.querySelector?.('video');
                        if (v && (v.currentSrc || v.src)) return v.currentSrc || v.src;
                        const src = node.querySelector?.('source[src]');
                        if (src && src.src) return src.src;
                        return '';
                    };

                    const candidates = Array.from(document.querySelectorAll('a[href*="/pin/"], a[href*="pin.it/"], video'));
                    let made = 0;
                    candidates.forEach((el) => {
                        let card = el.closest('[data-test-id="pin"], [data-test-id="pinWrapper"], [role="listitem"]');
                        if (!card && el.tagName === 'A') card = el;
                        if (!card) card = el.closest('div') || el;
                        const url = getUrl(card) || getUrl(el);
                        if (!url || card.querySelector(':scope > .mibit-check')) return;
                        const cs = window.getComputedStyle(card);
                        if (cs.position === 'static') card.style.position = 'relative';
                        card.classList.add('mibit-pin-wrap');
                        card.dataset.mibitUrl = url;

                        const cb = document.createElement('input');
                        cb.type = 'checkbox';
                        cb.className = 'mibit-check';
                        cb.title = 'Marcar para baixar';
                        cb.onclick = (ev) => {
                            ev.stopPropagation();
                            card.classList.toggle('mibit-selected', cb.checked);
                        };
                        card.prepend(cb);

                        const badge = document.createElement('div');
                        badge.className = 'mibit-badge';
                        badge.textContent = 'Mibit';
                        card.prepend(badge);
                        made++;
                    });
                    return made;
                }
                """
            )
            self.log_msg(f"Caixinhas adicionadas em {count} card(s). Role a página e clique de novo para adicionar nos novos pins carregados.")
            self.status.set("Caixinhas prontas")
        except Exception as e:
            self.log_msg(f"Erro ao colocar caixinhas: {e}")
            self.status.set("Erro")

    def import_checked(self):
        if not self.page:
            messagebox.showinfo("Abra primeiro", "Clique em 'Abrir Pinterest' antes.")
            return
        try:
            results = self.page.evaluate(
                r"""
                () => Array.from(document.querySelectorAll('.mibit-check:checked')).map(cb => {
                    const card = cb.closest('.mibit-pin-wrap') || cb.parentElement;
                    const urls = [];
                    const add = (u) => { if (u && !urls.includes(u)) urls.push(u); };
                    add(card?.dataset?.mibitUrl || '');
                    card?.querySelectorAll('video, source').forEach(el => {
                        add(el.currentSrc || el.src || el.getAttribute('src') || '');
                    });
                    card?.querySelectorAll('a[href]').forEach(a => {
                        if ((a.href || '').includes('/pin/') || (a.href || '').includes('pin.it/')) add(a.href);
                    });
                    return urls;
                }).flat().filter(Boolean)
                """
            )
            cleaned = []
            for u in results:
                nu = normalize_url(u)
                if looks_like_pinterest_media(nu) and nu not in cleaned:
                    cleaned.append(nu)
            self.add_urls(cleaned)
            self.log_msg(f"Importado(s) {len(cleaned)} item(ns) marcado(s).")
            self.status.set("Marcados importados")
        except Exception as e:
            self.log_msg(f"Erro ao pegar marcados: {e}")
            self.status.set("Erro")

    def export_cookies_for_download(self):
        if not self.context:
            return None
        try:
            cookies = self.context.cookies()
            write_netscape_cookies(cookies, COOKIE_FILE)
            self.log_msg("Cookies do Pinterest salvos para o downloader.")
            return COOKIE_FILE
        except Exception as e:
            self.log_msg(f"Aviso: não consegui salvar cookies do navegador: {e}")
            return None

    def add_urls(self, urls):
        added = 0
        for url in urls:
            if url and url not in self.items:
                self.items.append(url)
                self.listbox.insert("end", url)
                added += 1
        self.log_msg(f"Lista atual: {len(self.items)} item(ns).") if added else None

    def clear_list(self):
        self.items.clear()
        self.listbox.delete(0, "end")

    def download_all_items(self):
        # Tenta pegar os marcados na página automaticamente antes de baixar.
        if self.page:
            try:
                self.import_checked()
            except Exception:
                pass
        if not self.items:
            messagebox.showinfo("Nada marcado", "Marque os vídeos/cards na página e clique em 'Baixar marcados'.")
            return
        cookie_file = self.export_cookies_for_download()
        threading.Thread(target=self._download_thread, args=(list(self.items), cookie_file), daemon=True).start()

    def _download_thread(self, urls, cookie_file=None):
        if yt_dlp is None:
            self.log_msg("yt-dlp não instalado. Rode instalar.bat primeiro.")
            return
        out_dir = Path(self.download_dir.get()).expanduser()
        out_dir.mkdir(parents=True, exist_ok=True)
        self.status.set("Baixando...")

        class Logger:
            def __init__(self, app):
                self.app = app
            def debug(self, msg):
                if msg and not str(msg).startswith("[debug]"):
                    self.app.log_msg(str(msg))
            def warning(self, msg):
                self.app.log_msg("Aviso: " + str(msg))
            def error(self, msg):
                self.app.log_msg("Erro: " + str(msg))

        def hook(d):
            if d.get("status") == "downloading":
                filename = Path(d.get("filename", "video")).name
                percent = d.get("_percent_str", "").strip()
                self.log_msg(f"Baixando {filename} {percent}")
            elif d.get("status") == "finished":
                self.log_msg(f"Finalizado: {Path(d.get('filename', '')).name}")

        opts = {
            "format": "bestvideo*+bestaudio/best",
            "merge_output_format": "mp4",
            "outtmpl": str(out_dir / "%(title).80s_%(id)s.%(ext)s"),
            "noplaylist": True,
            "ignoreerrors": True,
            "restrictfilenames": True,
            "windowsfilenames": True,
            "logger": Logger(self),
            "progress_hooks": [hook],
            "http_headers": {"User-Agent": "Mozilla/5.0", "Referer": "https://www.pinterest.com/"},
        }
        if cookie_file and Path(cookie_file).exists():
            opts["cookiefile"] = cookie_file

        self.log_msg(f"Iniciando {len(urls)} download(s) em: {out_dir}")
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                ydl.download(urls)
            self.log_msg("Downloads concluídos.")
            self.status.set("Concluído")
        except Exception as e:
            self.log_msg(f"Erro geral no download: {e}")
            self.status.set("Erro")

    def on_close(self):
        try:
            if self.context:
                self.context.close()
            if self.playwright:
                self.playwright.stop()
        except Exception:
            pass
        self.root.destroy()


if __name__ == "__main__":
    root = tk.Tk()
    app = App(root)
    root.protocol("WM_DELETE_WINDOW", app.on_close)
    root.mainloop()
