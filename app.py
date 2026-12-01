import streamlit as st
import fitz  # PyMuPDF
import ebooklib
from ebooklib import epub
from bs4 import BeautifulSoup
import html as html_lib
import re
import uuid
import os
import shutil

MAX_MOBI_EXTRACTED = 50 * 1024 * 1024  # 50 MB


# ── Traducción (Argos Translate — local, sin API key) ─────────────────────────

@st.cache_resource(show_spinner=False)
def _load_argos():
    """Descarga e instala el modelo EN→ES de Argos. Se ejecuta solo una vez."""
    try:
        from argostranslate import package, translate
        package.update_package_index()
        available = package.get_available_packages()
        pkg = next((p for p in available if p.from_code == "en" and p.to_code == "es"), None)
        if pkg:
            package.install_from_path(pkg.download())
        installed = translate.get_installed_languages()
        from_lang = next((l for l in installed if l.code == "en"), None)
        to_lang = next((l for l in installed if l.code == "es"), None)
        if from_lang and to_lang:
            return from_lang.get_translation(to_lang)
    except Exception as e:
        return None
    return None


def translate_text(text):
    if not text or len(text.strip()) < 3:
        return text
    try:
        t = _load_argos()
        if t:
            return t.translate(text) or text
    except Exception:
        pass
    return text


def translate_chapter(text, status_fn=None, label="Traduciendo…"):
    """Traduce capítulo párrafo a párrafo."""
    paragraphs = re.split(r'\n{2,}', text)
    translated = []
    for i, para in enumerate(paragraphs):
        para = para.strip()
        if not para:
            continue
        if status_fn:
            status_fn(f"{label} — párrafo {i+1}/{len(paragraphs)}")
        translated.append(translate_text(para) if len(para) > 3 else para)
    return '\n\n'.join(translated)


# ── Extracción de texto ───────────────────────────────────────────────────────

def extract_pdf_text(pdf_path):
    """Extrae texto en bloques (párrafos reales, sin saltos de línea incorrectos)."""
    doc = fitz.open(pdf_path)
    pages_text = []
    for page in doc:
        blocks = page.get_text("blocks")  # (x0,y0,x1,y1,text,block_no,block_type)
        # Ordenar por posición (top→bottom, left→right) y tomar solo bloques de texto
        blocks_sorted = sorted(
            (b for b in blocks if b[6] == 0 and b[4].strip()),
            key=lambda b: (round(b[1] / 10), b[0])
        )
        # Dentro de cada bloque unir las líneas en un párrafo
        paragraphs = [b[4].replace('\n', ' ').strip() for b in blocks_sorted]
        pages_text.append('\n\n'.join(paragraphs))
    doc.close()
    return pages_text


def detect_repeated_headers(pages_text):
    from collections import Counter
    candidates = []
    for page in pages_text:
        paras = [p.strip() for p in page.split('\n\n') if p.strip()]
        if paras:
            candidates.append(paras[0])
            if len(paras) > 1:
                candidates.append(paras[-1])
    counter = Counter(candidates)
    threshold = max(3, len(pages_text) * 0.25)
    return {t for t, c in counter.items() if c >= threshold and 1 <= len(t) <= 80}


def clean_text(text):
    text = re.sub(r'^\s*\d+\s*$', '', text, flags=re.MULTILINE)
    text = re.sub(r'\n{3,}', '\n\n', text)
    return text.strip()


# ── Capítulos ─────────────────────────────────────────────────────────────────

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
    chapters, current_title, current_paras = [], "Prólogo", []
    for para in full_text.split('\n\n'):
        stripped = para.strip()
        if is_chapter_heading(stripped):
            if current_paras:
                chapters.append({'title': current_title,
                                  'content': '\n\n'.join(current_paras)})
            current_title, current_paras = stripped, []
        else:
            if stripped:
                current_paras.append(stripped)
    if current_paras:
        chapters.append({'title': current_title,
                          'content': '\n\n'.join(current_paras)})
    return chapters if len(chapters) > 1 else [{'title': 'Contenido', 'content': full_text}]


# ── EPUB builder ──────────────────────────────────────────────────────────────

def text_to_html(chapter):
    paragraphs = re.split(r'\n{2,}', chapter['content'])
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
              and len(para.split()) <= 3):
            result += f'<p><em><strong>{safe}</strong></em></p>\n'
        elif para.strip().startswith(('Querido diario', 'Querido Diario', 'Dear Diary')):
            result += f'<p><em>{safe}</em></p>\n'
        else:
            result += f'<p>{safe}</p>\n'
    return result


def build_epub(title, author, chapters, lang='es', cover_bytes=None):
    book = epub.EpubBook()
    book.set_identifier(str(uuid.uuid4()))
    book.set_title(title)
    book.set_language(lang)
    book.add_author(author)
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
    try:
        doc = fitz.open(pdf_path)
        page = doc[0]
        zoom = min(2.0, 1600 / max(page.rect.width, page.rect.height, 1))
        pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), colorspace=fitz.csRGB)
        img = pix.tobytes("jpeg", jpg_quality=85)
        doc.close()
        return img
    except Exception:
        return None


def extract_text_from_mobi(mobi_bytes):
    import mobi as mobi_lib
    tmp = f'/tmp/{uuid.uuid4()}.mobi'
    tempdir = None
    with open(tmp, 'wb') as f:
        f.write(mobi_bytes)
    try:
        tempdir, outfile = mobi_lib.extract(tmp)
        if os.path.getsize(outfile) > MAX_MOBI_EXTRACTED:
            raise ValueError("Archivo demasiado grande (>50 MB)")
        with open(outfile, 'r', encoding='utf-8', errors='ignore') as f:
            html_content = f.read()
        soup = BeautifulSoup(html_content, 'html.parser')
        return soup.get_text('\n')
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
        if tempdir:
            shutil.rmtree(tempdir, ignore_errors=True)


# ── UI ────────────────────────────────────────────────────────────────────────

st.set_page_config(page_title="📚 Conversor PDF/EPUB", page_icon="📚", layout="centered")
st.title("📚 Conversor PDF → EPUB")
st.caption("Convierte PDFs y MOBIs a EPUB para Kindle · Traducción inglés → español incluida.")

tab1, tab2, tab3 = st.tabs(["📄 PDF → EPUB", "📱 MOBI → EPUB", "🌐 EPUB → Español"])


# ── Tab 1: PDF → EPUB ────────────────────────────────────────────────────────
with tab1:
    pdf_file = st.file_uploader("Sube tu PDF", type=["pdf"])
    book_title = st.text_input("Título del libro", placeholder="(opcional)")
    author_name = st.text_input("Autor", placeholder="(opcional)")
    col1, col2 = st.columns(2)
    with col1:
        do_translate = st.checkbox("Traducir al español (libro en inglés)")
    with col2:
        use_cover = st.checkbox("Usar portada del PDF", value=True)

    if do_translate:
        st.caption("ℹ️ La primera traducción descarga el modelo (~100 MB). Las siguientes son inmediatas.")
        st.caption("⚠️ La traducción no abandona tu dispositivo — el modelo corre en el servidor.")

    if st.button("🔄 Convertir a EPUB", type="primary", disabled=(pdf_file is None)):
        prog = st.progress(0)
        msg = st.empty()
        result_slot = st.empty()
        try:
            msg.text("Extrayendo texto y portada…")
            prog.progress(5)
            tmp = f'/tmp/{uuid.uuid4()}.pdf'
            with open(tmp, 'wb') as f:
                f.write(pdf_file.getbuffer())

            cover_bytes = extract_cover_from_pdf(tmp) if use_cover else None

            msg.text("Leyendo páginas del PDF…")
            prog.progress(15)
            pages_text = extract_pdf_text(tmp)
            os.remove(tmp)

            msg.text("Eliminando cabeceras y pies de página repetidos…")
            prog.progress(25)
            repeated = detect_repeated_headers(pages_text)
            cleaned = []
            for page in pages_text:
                paras = [p for p in page.split('\n\n') if p.strip() not in repeated]
                cleaned.append('\n\n'.join(paras))
            full_text = clean_text('\n\n'.join(cleaned))

            msg.text("Detectando capítulos…")
            prog.progress(35)
            chapters = split_into_chapters(full_text)

            if do_translate:
                for i, ch in enumerate(chapters):
                    prog.progress(35 + int(55 * i / max(len(chapters), 1)))
                    ch['content'] = translate_chapter(
                        ch['content'],
                        status_fn=lambda s: msg.text(s),
                        label=f"Cap. {i+1}/{len(chapters)}"
                    )

            msg.text("Generando EPUB…")
            prog.progress(93)
            title = book_title.strip() or os.path.splitext(pdf_file.name)[0]
            author = author_name.strip() or "Autor desconocido"
            out = build_epub(title, author, chapters, cover_bytes=cover_bytes)
            data = epub_bytes_from_path(out)

            prog.progress(100)
            msg.empty()
            prog.empty()

            st.success(f"✅ {len(chapters)} capítulos · EPUB listo")
            st.warning("⬇️ Descarga el EPUB ahora — si cierras o bloqueas la pantalla tendrás que reconvertir.")
            st.download_button("⬇️ Descargar EPUB", data=data,
                               file_name=f"{title}.epub", mime="application/epub+zip")

        except Exception as e:
            msg.empty()
            st.error(f"Error: {e}")


# ── Tab 2: MOBI → EPUB ───────────────────────────────────────────────────────
with tab2:
    mobi_file = st.file_uploader("Sube tu MOBI", type=["mobi", "azw", "azw3"])
    mobi_title = st.text_input("Título", placeholder="(opcional)", key="mobi_title")
    mobi_author = st.text_input("Autor", placeholder="(opcional)", key="mobi_author")
    mobi_translate = st.checkbox("Traducir al español (libro en inglés)", key="mobi_trans")
    st.info("⚠️ Los archivos con protección DRM de Amazon no se pueden convertir.")

    if st.button("🔄 Convertir MOBI a EPUB", type="primary", disabled=(mobi_file is None)):
        prog3 = st.progress(0)
        msg3 = st.empty()
        try:
            msg3.text("Extrayendo texto del MOBI…")
            prog3.progress(10)
            full_text = extract_text_from_mobi(bytes(mobi_file.getbuffer()))
            full_text = clean_text(full_text)
            prog3.progress(30)

            msg3.text("Detectando capítulos…")
            chapters = split_into_chapters(full_text)
            prog3.progress(40)

            if mobi_translate:
                for i, ch in enumerate(chapters):
                    prog3.progress(40 + int(50 * i / max(len(chapters), 1)))
                    ch['content'] = translate_chapter(
                        ch['content'],
                        status_fn=lambda s: msg3.text(s),
                        label=f"Cap. {i+1}/{len(chapters)}"
                    )

            msg3.text("Generando EPUB…")
            prog3.progress(93)
            title = mobi_title.strip() or os.path.splitext(mobi_file.name)[0]
            author = mobi_author.strip() or "Autor desconocido"
            out = build_epub(title, author, chapters)
            data = epub_bytes_from_path(out)

            prog3.progress(100)
            msg3.empty()
            prog3.empty()

            st.success(f"✅ {len(chapters)} capítulos · EPUB listo")
            st.warning("⬇️ Descarga el EPUB ahora — si cierras la pantalla tendrás que reconvertir.")
            st.download_button("⬇️ Descargar EPUB", data=data,
                               file_name=f"{title}.epub", mime="application/epub+zip")

        except Exception as e:
            msg3.empty()
            st.error(f"Error: {e}")


# ── Tab 3: EPUB → Español ────────────────────────────────────────────────────
with tab3:
    epub_file = st.file_uploader("Sube tu EPUB (en inglés)", type=["epub"])
    st.caption("ℹ️ La traducción corre en el servidor, el archivo no sale al exterior.")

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
                    translated = translate_text(original[:3000])
                    if translated and translated != original:
                        tag.string = translated
                item.content = str(soup).encode('utf-8')

            msg2.text("Guardando EPUB traducido…")
            prog2.progress(95)
            out = f'/tmp/{uuid.uuid4()}.epub'
            epub.write_epub(out, book)
            data = epub_bytes_from_path(out)

            prog2.progress(100)
            msg2.empty()
            prog2.empty()

            st.success("✅ Traducción completada.")
            st.warning("⬇️ Descarga el EPUB ahora — si cierras la pantalla tendrás que reconvertir.")
            st.download_button("⬇️ Descargar EPUB en español", data=data,
                               file_name=f"ES_{epub_file.name}", mime="application/epub+zip")

        except Exception as e:
            msg2.empty()
            st.error(f"Error: {e}")

st.divider()
st.caption("Los archivos se procesan en el servidor y no se almacenan.")
