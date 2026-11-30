import streamlit as st
import fitz  # PyMuPDF
import ebooklib
from ebooklib import epub
from bs4 import BeautifulSoup
from deep_translator import GoogleTranslator
import re
import uuid
import time
import os


# ── Helpers ──────────────────────────────────────────────────────────────────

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
    chapters = []
    current_title = "Prólogo"
    current_lines = []
    for line in full_text.split('\n'):
        if is_chapter_heading(line):
            if current_lines:
                chapters.append({'title': current_title,
                                  'content': '\n'.join(current_lines).strip()})
            current_title = line.strip()
            current_lines = []
        else:
            current_lines.append(line)
    if current_lines:
        chapters.append({'title': current_title,
                          'content': '\n'.join(current_lines).strip()})
    return chapters if len(chapters) > 1 else [{'title': 'Contenido', 'content': full_text}]


def text_to_html(chapter):
    paragraphs = re.split(r'\n{2,}', chapter['content'])
    html = f'<h1>{chapter["title"]}</h1>\n'
    for para in paragraphs:
        para = para.strip()
        if not para:
            continue
        # Sub-encabezados: líneas cortas en mayúsculas (secciones dentro del capítulo)
        if para.isupper() and len(para) < 40:
            html += f'<h2>{para}</h2>\n'
        # Nombre de POV: línea sola, corta, solo letras/espacios, sin puntuación
        elif (len(para) <= 20 and re.match(r'^[A-Za-záéíóúüñÁÉÍÓÚÜÑ\s]+$', para)
              and '\n' not in para and len(para.split()) <= 3):
            html += f'<p><em><strong>{para}</strong></em></p>\n'
        # Entradas de diario
        elif para.strip().startswith(('Querido diario', 'Querido Diario')):
            safe = para.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;').replace('\n', '<br/>')
            html += f'<p><em>{safe}</em></p>\n'
        else:
            safe = (para.replace('&', '&amp;')
                       .replace('<', '&lt;')
                       .replace('>', '&gt;')
                       .replace('\n', '<br/>'))
            html += f'<p>{safe}</p>\n'
    return html


def build_epub(title, author, chapters, lang='es'):
    book = epub.EpubBook()
    book.set_identifier(str(uuid.uuid4()))
    book.set_title(title)
    book.set_language(lang)
    book.add_author(author)
    # Metadatos de rendition: habilita animaciones de paso de página en Kindle
    book.add_metadata(None, 'meta', 'reflowable', {'property': 'rendition:layout'})
    book.add_metadata(None, 'meta', 'paginated', {'property': 'rendition:flow'})
    book.add_metadata(None, 'meta', 'auto', {'property': 'rendition:spread'})
    book.add_metadata(None, 'meta', 'auto', {'property': 'rendition:orientation'})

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


def translate_chunks(text, status_fn=None, label="Traduciendo…"):
    MAX = 4000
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
        try:
            result = GoogleTranslator(source='en', target='es').translate(chunk)
            translated.append(result or chunk)
        except Exception:
            translated.append(chunk)
        time.sleep(0.4)
    return '\n\n'.join(translated)


def epub_bytes_from_path(path):
    with open(path, 'rb') as f:
        data = f.read()
    os.remove(path)
    return data


# ── UI ───────────────────────────────────────────────────────────────────────

st.set_page_config(page_title="📚 Conversor PDF/EPUB", page_icon="📚", layout="centered")
st.title("📚 Conversor PDF → EPUB")
st.caption("Convierte tus PDFs a EPUB para Kindle, con traducción opcional al español.")

tab1, tab2 = st.tabs(["📄 PDF → EPUB", "🌐 EPUB → Español"])

# ── Tab 1: PDF → EPUB ────────────────────────────────────────────────────────
with tab1:
    pdf_file = st.file_uploader("Sube tu PDF", type=["pdf"])
    book_title = st.text_input("Título del libro", placeholder="(opcional, se detecta del nombre del archivo)")
    author_name = st.text_input("Autor", placeholder="(opcional)")
    do_translate = st.checkbox("El libro está en inglés — traducir al español")

    if st.button("🔄 Convertir a EPUB", type="primary", disabled=(pdf_file is None)):
        prog = st.progress(0)
        msg = st.empty()

        try:
            # 1. Guardar PDF temporalmente
            msg.text("Extrayendo texto del PDF…")
            prog.progress(5)
            tmp = f'/tmp/{uuid.uuid4()}.pdf'
            with open(tmp, 'wb') as f:
                f.write(pdf_file.getbuffer())

            doc = fitz.open(tmp)
            pages_text = [page.get_text("text") for page in doc]
            doc.close()
            os.remove(tmp)
            prog.progress(20)

            # 2. Limpiar
            msg.text("Eliminando cabeceras y números de página repetidos…")
            repeated = detect_repeated_headers(pages_text)
            cleaned = []
            for page in pages_text:
                lines = [l for l in page.split('\n') if l.strip() not in repeated]
                cleaned.append('\n'.join(lines))
            full_text = clean_text('\n'.join(cleaned))
            prog.progress(35)

            # 3. Capítulos
            msg.text("Detectando capítulos…")
            chapters = split_into_chapters(full_text)
            prog.progress(45)

            # 4. Traducir (opcional)
            if do_translate:
                for i, ch in enumerate(chapters):
                    pct = 45 + int(45 * i / max(len(chapters), 1))
                    prog.progress(pct)
                    ch['content'] = translate_chunks(
                        ch['content'],
                        status_fn=lambda s: msg.text(s),
                        label=f"Capítulo {i+1}/{len(chapters)}"
                    )

            # 5. Generar EPUB
            msg.text("Generando EPUB…")
            prog.progress(92)
            title = book_title.strip() or os.path.splitext(pdf_file.name)[0]
            author = author_name.strip() or "Autor desconocido"
            out = build_epub(title, author, chapters)
            data = epub_bytes_from_path(out)

            prog.progress(100)
            msg.empty()
            st.success(f"✅ {len(chapters)} capítulos detectados. ¡EPUB listo!")
            st.download_button(
                "⬇️ Descargar EPUB",
                data=data,
                file_name=f"{title}.epub",
                mime="application/epub+zip",
            )

        except Exception as e:
            msg.empty()
            st.error(f"Error: {e}")

# ── Tab 2: EPUB → Español ────────────────────────────────────────────────────
with tab2:
    epub_file = st.file_uploader("Sube tu EPUB (en inglés)", type=["epub"])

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
                    try:
                        translated = GoogleTranslator(source='en', target='es').translate(
                            original[:4500])
                        tag.clear()
                        tag.append(BeautifulSoup(translated or original, 'html.parser'))
                        time.sleep(0.3)
                    except Exception:
                        pass
                item.content = str(soup).encode('utf-8')

            msg2.text("Guardando EPUB traducido…")
            prog2.progress(95)
            out = f'/tmp/{uuid.uuid4()}.epub'
            epub.write_epub(out, book)
            data = epub_bytes_from_path(out)

            prog2.progress(100)
            msg2.empty()
            st.success("✅ Traducción completada.")
            st.download_button(
                "⬇️ Descargar EPUB en español",
                data=data,
                file_name=f"ES_{epub_file.name}",
                mime="application/epub+zip",
            )

        except Exception as e:
            msg2.empty()
            st.error(f"Error: {e}")

st.divider()
st.caption("Los archivos se procesan en memoria y no se almacenan en el servidor.")
