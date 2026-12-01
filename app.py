import streamlit as st
import fitz  # PyMuPDF
import ebooklib
from ebooklib import epub
from bs4 import BeautifulSoup
import requests
import html as html_lib
import re
import uuid
import time
import os
import shutil

MAX_MOBI_EXTRACTED = 50 * 1024 * 1024  # 50 MB


# ── Traducción ────────────────────────────────────────────────────────────────

# Instancias públicas de LibreTranslate (sin API key, gratuitas)
LIBRE_ENDPOINTS = [
    "https://translate.argosopentech.com/translate",
    "https://libretranslate.de/translate",
    "https://translate.terraprint.co/translate",
]

def translate_text(text, source='en', target='es'):
    """Traduce usando LibreTranslate público. Fallback a deep_translator."""
    if not text or len(text.strip()) < 3:
        return text
    for endpoint in LIBRE_ENDPOINTS:
        try:
            r = requests.post(
                endpoint,
                json={"q": text, "source": source, "target": target, "format": "text"},
                headers={"Content-Type": "application/json"},
                timeout=20,
            )
            if r.status_code == 200:
                result = r.json().get("translatedText", "")
                if result:
                    return result
        except Exception:
            continue
    # Fallback: deep_translator
    try:
        from deep_translator import GoogleTranslator
        return GoogleTranslator(source=source, target=target).translate(text[:5000]) or text
    except Exception:
        return text


def translate_chunks(text, status_fn=None, label="Traduciendo…"):
    MAX = 1500  # límite seguro para LibreTranslate público
    paragraphs = re.split(r'\n{2,}', text)
    chunks, current, current_len = [], [], 0
    for para in paragraphs:
        if current_len + len(para) > MAX and current:
            chunks.append('\n\n'.join(current))
            current, current_len = [para], len(para)
        else:
            current.append(para)
            current_len += len(para)
    if current:
        chunks.append('\n\n'.join(current))

    translated = []
    for i, chunk in enumerate(chunks):
        if status_fn:
            status_fn(f"{label} ({i+1}/{len(chunks)})")
        translated.append(translate_text(chunk))
        time.sleep(0.3)
    return '\n\n'.join(translated)


# ── Texto / Limpieza ──────────────────────────────────────────────────────────

def clean_text(text):
    text = re.sub(r'^\s*\d+\s*$', '', text, flags=re.MULTILINE)
    text = re.sub(r'\n{3,}', '\n\n', text)
    return text.strip()


def detect_repeated_headers(pages_text):
    from collections import Counter
    candidates = []
    for page in pages_text:
        lines = [l.strip() for l in page.strip().split('\n') if l.strip()]
        if lines:
            candidates.append(lines[0])
            if len(lines) > 1:
                candidates.append(lines[-1])
    counter = Counter(candidates)
    threshold = max(3, len(pages_text) * 0.25)
    return {line for line, count in counter.items()
            if count >= threshold and 1 <= len(line) <= 60}


def is_chapter_heading(line):
    stripped = line.strip()
    if not stripped or len(stripped) > 60:
        return False
    if stripped.isupper() and re.match(r'^[\w\s\-]+$', stripped) and len(stripped.split()) <= 5:
        return True
    if re.match(r'^(cap[ií]tulo|chapter|parte|part)\s+[\w\d]+\s*$', stripped, re.IGNORECASE):
        return True
    return False


def split_into_chapters(full_text):
    chapters, current_title, current_lines = [], "Prólogo", []
    for line in full_text.split('\n'):
        if is_chapter_heading(line):
            if current_lines:
                chapters.append({'title': current_title,
                                  'content': '\n'.join(current_lines).strip()})
            current_title, current_lines = line.strip(), []
        else:
            current_lines.append(line)
    if current_lines:
        chapters.append({'title': current_title,
                          'content': '\n'.join(current_lines).strip()})
    return chapters if len(chapters) > 1 else [{'title': 'Contenido', 'content': full_text}]


def text_to_html(chapter):
    paragraphs = re.split(r'\n{2,}', chapter['content'])
    # Escape the chapter title itself
    h1 = html_lib.escape(chapter["title"])
    result = f'<h1>{h1}</h1>\n'
    for para in paragraphs:
        para = para.strip()
        if not para:
            continue
        safe = html_lib.escape(para).replace('\n', '<br/>')
        if para.isupper() and len(para) < 40:
            result += f'<h2>{safe}</h2>\n'
        elif (len(para) <= 20 and re.match(r'^[A-Za-záéíóúüñÁÉÍÓÚÜÑ\s]+$', para)
              and '\n' not in para and len(para.split()) <= 3):
            result += f'<p><em><strong>{safe}</strong></em></p>\n'
        elif para.strip().startswith(('Querido diario', 'Querido Diario', 'Dear Diary')):
            result += f'<p><em>{safe}</em></p>\n'
        else:
            result += f'<p>{safe}</p>\n'
    return result


# ── EPUB builder ──────────────────────────────────────────────────────────────

def build_epub(title, author, chapters, lang='es', cover_bytes=None):
    book = epub.EpubBook()
    book.set_identifier(str(uuid.uuid4()))
    book.set_title(title)
    book.set_language(lang)
    book.add_author(author)
    # Metadatos rendition: habilita animaciones de paso de página en Kindle
    book.add_metadata(None, 'meta', 'reflowable', {'property': 'rendition:layout'})
    book.add_metadata(None, 'meta', 'paginated', {'property': 'rendition:flow'})
    book.add_metadata(None, 'meta', 'auto', {'property': 'rendition:spread'})
    book.add_metadata(None, 'meta', 'auto', {'property': 'rendition:orientation'})

    if cover_bytes:
        book.set_cover("images/cover.jpg", cover_bytes)

    epub_chapters = []
    for i, ch in enumerate(chapters):
        item = epub.EpubHtml(title=ch['title'],
                              file_name=f'chap_{i+1:03d}.xhtml', lang=lang)
        item.lang = lang
        item.content = text_to_html(ch)
        book.add_item(item)
        epub_chapters.append(item)

    book.toc = tuple(epub_chapters)
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = ['nav'] + epub_chapters

    path = f'/tmp/{uuid.uuid4()}.epub'
    epub.write_epub(path, book)
    return path


def epub_bytes_from_path(path):
    with open(path, 'rb') as f:
        data = f.read()
    os.remove(path)
    return data


def extract_cover_from_pdf(pdf_path):
    """Renderiza la primera página del PDF como JPEG para portada."""
    try:
        doc = fitz.open(pdf_path)
        page = doc[0]
        # Limitar zoom para mantener la imagen por debajo de ~1600px en el lado mayor
        zoom = min(2.0, 1600 / max(page.rect.width, page.rect.height, 1))
        pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), colorspace=fitz.csRGB)
        img = pix.tobytes("jpeg", jpg_quality=85)
        doc.close()
        return img
    except Exception:
        return None


def extract_text_from_mobi(mobi_bytes):
    """Extrae texto de un archivo MOBI usando la librería mobi."""
    import mobi as mobi_lib
    tmp = f'/tmp/{uuid.uuid4()}.mobi'
    tempdir = None
    with open(tmp, 'wb') as f:
        f.write(mobi_bytes)
    try:
        tempdir, outfile = mobi_lib.extract(tmp)
        size = os.path.getsize(outfile)
        if size > MAX_MOBI_EXTRACTED:
            raise ValueError(f"Archivo extraído demasiado grande ({size/1024/1024:.1f} MB, máximo 50 MB)")
        with open(outfile, 'r', encoding='utf-8', errors='ignore') as f:
            html_content = f.read()
        soup = BeautifulSoup(html_content, 'html.parser')
        return soup.get_text('\n')
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
        if tempdir:
            shutil.rmtree(tempdir, ignore_errors=True)


# ── Session state ─────────────────────────────────────────────────────────────

for key in ('form_key', 'pdf_result', 'epub_result', 'mobi_result'):
    if key not in st.session_state:
        st.session_state[key] = 0 if key == 'form_key' else None


def reset_form():
    st.session_state.pdf_result = None
    st.session_state.epub_result = None
    st.session_state.mobi_result = None
    st.session_state.form_key += 1


# ── UI ────────────────────────────────────────────────────────────────────────

st.set_page_config(page_title="📚 Conversor PDF/EPUB", page_icon="📚", layout="centered")
st.title("📚 Conversor PDF → EPUB")
st.caption("Convierte PDFs y MOBIs a EPUB para Kindle · Traducción inglés → español incluida.")

fk = st.session_state.form_key

tab1, tab2, tab3 = st.tabs(["📄 PDF → EPUB", "📱 MOBI → EPUB", "🌐 EPUB → Español"])


# ── Tab 1: PDF → EPUB ────────────────────────────────────────────────────────
with tab1:
    if st.session_state.pdf_result:
        r = st.session_state.pdf_result
        st.success(f"✅ {r['chapters']} capítulos detectados. ¡EPUB listo para descargar!")
        st.download_button("⬇️ Descargar EPUB", data=r['data'],
                           file_name=r['filename'], mime="application/epub+zip")
        if st.button("🔄 Convertir otro libro", key="pdf_reset"):
            reset_form()
            st.rerun()
    else:
        pdf_file = st.file_uploader("Sube tu PDF", type=["pdf"], key=f"pdf_{fk}")
        book_title = st.text_input("Título del libro", placeholder="(opcional)", key=f"title_{fk}")
        author_name = st.text_input("Autor", placeholder="(opcional)", key=f"author_{fk}")
        col1, col2 = st.columns(2)
        with col1:
            do_translate = st.checkbox("Traducir al español (libro en inglés)", key=f"trans_{fk}")
        with col2:
            use_cover = st.checkbox("Usar portada del PDF", value=True, key=f"cover_{fk}")
        if do_translate:
            st.caption("ℹ️ Al traducir, el texto del libro se envía a servidores públicos de LibreTranslate para su procesamiento.")

        if st.button("🔄 Convertir a EPUB", type="primary", disabled=(pdf_file is None)):
            prog = st.progress(0)
            msg = st.empty()
            try:
                msg.text("Extrayendo texto y portada…")
                prog.progress(5)
                tmp = f'/tmp/{uuid.uuid4()}.pdf'
                with open(tmp, 'wb') as f:
                    f.write(pdf_file.getbuffer())

                cover_bytes = extract_cover_from_pdf(tmp) if use_cover else None

                doc = fitz.open(tmp)
                pages_text = [page.get_text("text") for page in doc]
                doc.close()
                os.remove(tmp)
                prog.progress(20)

                msg.text("Eliminando cabeceras repetidas…")
                repeated = detect_repeated_headers(pages_text)
                cleaned = ['\n'.join(l for l in page.split('\n') if l.strip() not in repeated)
                           for page in pages_text]
                full_text = clean_text('\n'.join(cleaned))
                prog.progress(35)

                msg.text("Detectando capítulos…")
                chapters = split_into_chapters(full_text)
                prog.progress(45)

                if do_translate:
                    for i, ch in enumerate(chapters):
                        prog.progress(45 + int(45 * i / max(len(chapters), 1)))
                        ch['content'] = translate_chunks(
                            ch['content'],
                            status_fn=lambda s: msg.text(s),
                            label=f"Cap. {i+1}/{len(chapters)}"
                        )

                msg.text("Generando EPUB…")
                prog.progress(92)
                title = book_title.strip() or os.path.splitext(pdf_file.name)[0]
                author = author_name.strip() or "Autor desconocido"
                out = build_epub(title, author, chapters, cover_bytes=cover_bytes)
                data = epub_bytes_from_path(out)
                prog.progress(100)
                msg.empty()

                st.session_state.pdf_result = {
                    'data': data, 'filename': f"{title}.epub", 'chapters': len(chapters)
                }
                st.rerun()

            except Exception as e:
                msg.empty()
                st.error(f"Error: {e}")


# ── Tab 2: MOBI → EPUB ───────────────────────────────────────────────────────
with tab2:
    if st.session_state.mobi_result:
        r = st.session_state.mobi_result
        st.success(f"✅ {r['chapters']} capítulos detectados. ¡EPUB listo!")
        st.download_button("⬇️ Descargar EPUB", data=r['data'],
                           file_name=r['filename'], mime="application/epub+zip")
        if st.button("🔄 Convertir otro MOBI", key="mobi_reset"):
            reset_form()
            st.rerun()
    else:
        mobi_file = st.file_uploader("Sube tu MOBI", type=["mobi", "azw", "azw3"], key=f"mobi_{fk}")
        mobi_title = st.text_input("Título", placeholder="(opcional)", key=f"mobi_title_{fk}")
        mobi_author = st.text_input("Autor", placeholder="(opcional)", key=f"mobi_author_{fk}")
        mobi_translate = st.checkbox("Traducir al español (libro en inglés)", key=f"mobi_trans_{fk}")
        if mobi_translate:
            st.caption("ℹ️ Al traducir, el texto del libro se envía a servidores públicos de LibreTranslate.")

        st.info("⚠️ Los archivos MOBI con protección DRM de Amazon no se pueden convertir.")

        if st.button("🔄 Convertir MOBI a EPUB", type="primary", disabled=(mobi_file is None)):
            prog3 = st.progress(0)
            msg3 = st.empty()
            try:
                msg3.text("Extrayendo texto del MOBI…")
                prog3.progress(10)
                full_text = extract_text_from_mobi(bytes(mobi_file.getbuffer()))
                full_text = clean_text(full_text)
                prog3.progress(35)

                msg3.text("Detectando capítulos…")
                chapters = split_into_chapters(full_text)
                prog3.progress(45)

                if mobi_translate:
                    for i, ch in enumerate(chapters):
                        prog3.progress(45 + int(45 * i / max(len(chapters), 1)))
                        ch['content'] = translate_chunks(
                            ch['content'],
                            status_fn=lambda s: msg3.text(s),
                            label=f"Cap. {i+1}/{len(chapters)}"
                        )

                msg3.text("Generando EPUB…")
                prog3.progress(92)
                title = mobi_title.strip() or os.path.splitext(mobi_file.name)[0]
                author = mobi_author.strip() or "Autor desconocido"
                out = build_epub(title, author, chapters)
                data = epub_bytes_from_path(out)
                prog3.progress(100)
                msg3.empty()

                st.session_state.mobi_result = {
                    'data': data, 'filename': f"{title}.epub", 'chapters': len(chapters)
                }
                st.rerun()

            except Exception as e:
                msg3.empty()
                st.error(f"Error: {e}")


# ── Tab 3: EPUB → Español ────────────────────────────────────────────────────
with tab3:
    if st.session_state.epub_result:
        r = st.session_state.epub_result
        st.success("✅ Traducción completada.")
        st.download_button("⬇️ Descargar EPUB en español", data=r['data'],
                           file_name=r['filename'], mime="application/epub+zip")
        if st.button("🌐 Traducir otro EPUB", key="epub_reset"):
            reset_form()
            st.rerun()
    else:
        epub_file = st.file_uploader("Sube tu EPUB (en inglés)", type=["epub"], key=f"epub_{fk}")
        st.caption("ℹ️ El texto del libro se envía a servidores públicos de LibreTranslate para su traducción.")

        if st.button("🌐 Traducir al español", type="primary", disabled=(epub_file is None)):
            prog2 = st.progress(0)
            msg2 = st.empty()
            try:
                msg2.text("Leyendo EPUB…")
                tmp = f'/tmp/{uuid.uuid4()}.epub'
                with open(tmp, 'wb') as f:
                    f.write(epub_file.getbuffer())

                book = epub.read_epub(tmp)
                os.remove(tmp)
                items = list(book.get_items_of_type(ebooklib.ITEM_DOCUMENT))

                for i, item in enumerate(items):
                    pct = int(10 + 80 * i / max(len(items), 1))
                    prog2.progress(pct)
                    msg2.text(f"Traduciendo sección {i+1}/{len(items)}…")

                    soup = BeautifulSoup(item.get_content(), 'html.parser')
                    for tag in soup.find_all(['p', 'h1', 'h2', 'h3']):
                        original = tag.get_text().strip()
                        if len(original) < 5:
                            continue
                        translated = translate_text(original[:2000])
                        if translated and translated != original:
                            # Usar .string para insertar como texto plano (evita inyección HTML)
                            tag.string = translated
                    item.content = str(soup).encode('utf-8')

                msg2.text("Guardando EPUB traducido…")
                prog2.progress(95)
                out = f'/tmp/{uuid.uuid4()}.epub'
                epub.write_epub(out, book)
                data = epub_bytes_from_path(out)
                prog2.progress(100)
                msg2.empty()

                st.session_state.epub_result = {
                    'data': data, 'filename': f"ES_{epub_file.name}"
                }
                st.rerun()

            except Exception as e:
                msg2.empty()
                st.error(f"Error: {e}")

st.divider()
st.caption("Los archivos se procesan en memoria y no se almacenan en el servidor.")
