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


# ── Traducción ────────────────────────────────────────────────────────────────

def _has_deepl_key():
    return bool(st.secrets.get("DEEPL_API_KEY", ""))


@st.cache_resource(show_spinner=False)
def _get_deepl():
    key = st.secrets.get("DEEPL_API_KEY", "")
    if not key:
        return None
    try:
        import deepl
        return deepl.Translator(key)
    except Exception:
        return None


@st.cache_resource(show_spinner=False)
def _get_argos():
    """Fallback: Argos Translate EN→ES local."""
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
    except Exception:
        pass
    return None


def _normalize_en(text):
    """Limpia el texto inglés antes de enviarlo a Argos."""
    # Unir guiones de salto de línea: "cami-\nno" → "camino"
    text = re.sub(r'(\w)-\s*\n\s*(\w)', r'\1\2', text)
    # Aplanar saltos de línea internos
    text = re.sub(r'\n+', ' ', text)
    # Normalizar comillas tipográficas
    text = text.replace('“', '"').replace('”', '"')
    text = text.replace('‘', "'").replace('’', "'")
    # Normalizar rayas
    text = text.replace('—', ' — ').replace('–', ' - ')
    # Eliminar espacios múltiples
    text = re.sub(r' {2,}', ' ', text)
    return text.strip()


def _split_sentences(text):
    """Divide el texto en frases completas (heurística inglés)."""
    # Cortar después de . ! ? seguido de espacio y mayúscula/comilla
    parts = re.split(r'(?<=[.!?])\s+(?=[A-Z"\'«\d])', text)
    return [p.strip() for p in parts if p.strip()]


def _argos_translate(text):
    """Traduce con Argos usando chunking por frases para mejor calidad."""
    argos = _get_argos()
    if not argos:
        return text

    text = _normalize_en(text)
    if not text:
        return text

    # Textos cortos: traducir directo
    if len(text) <= 150:
        try:
            return re.sub(r'\n+', ' ', argos.translate(text)).strip()
        except Exception:
            return text

    # Textos largos: dividir en frases y traducir de a 1-2 frases
    # (Argos/MarianMT funciona mejor con unidades pequeñas y autocontenidas)
    sentences = _split_sentences(text)
    if len(sentences) <= 1:
        # No se pudo dividir: mandar de una vez, limitando tamaño
        try:
            return re.sub(r'\n+', ' ', argos.translate(text[:800])).strip()
        except Exception:
            return text

    # Agrupar en chunks de ~250 chars para dar algo de contexto sin exceder
    chunks, cur, cur_len = [], [], 0
    for s in sentences:
        if cur_len + len(s) > 250 and cur:
            chunks.append(' '.join(cur))
            cur, cur_len = [s], len(s)
        else:
            cur.append(s)
            cur_len += len(s)
    if cur:
        chunks.append(' '.join(cur))

    translated = []
    for chunk in chunks:
        try:
            t = re.sub(r'\n+', ' ', argos.translate(chunk)).strip()
            translated.append(t)
        except Exception:
            translated.append(chunk)

    return ' '.join(translated)


def translate_paragraph(text):
    """Traduce un párrafo. DeepL si está configurado, si no Argos."""
    if not text or len(text.strip()) < 3:
        return text
    deepl_client = _get_deepl()
    if deepl_client:
        try:
            return deepl_client.translate_text(text, target_lang="ES").text
        except Exception:
            pass
    return _argos_translate(text)


def translate_chapter_text(content, status_fn=None, label="Traduciendo…"):
    """Traduce el contenido de un capítulo completo."""
    deepl_client = _get_deepl()
    if deepl_client:
        try:
            if status_fn:
                status_fn(label)
            # DeepL acepta texto largo y preserva saltos de párrafo (\n\n)
            result = deepl_client.translate_text(content, target_lang="ES")
            return result.text
        except Exception:
            pass

    # Fallback: Argos párrafo a párrafo
    paragraphs = re.split(r'\n{2,}', content)
    translated = []
    for i, para in enumerate(paragraphs):
        para = para.strip()
        if not para:
            continue
        if status_fn and i % 5 == 0:
            status_fn(f"{label} — párrafo {i+1}/{len(paragraphs)}")
        translated.append(_argos_translate(para) if len(para) > 3 else para)
    return '\n\n'.join(translated)


def translate_epub_items(items, status_fn=None):
    """Traduce ítems HTML de un EPUB."""
    deepl_client = _get_deepl()
    for i, item in enumerate(items):
        if status_fn:
            status_fn(f"Traduciendo sección {i+1}/{len(items)}…")
        soup = BeautifulSoup(item.get_content(), 'html.parser')
        tags = [t for t in soup.find_all(['p', 'h1', 'h2', 'h3'])
                if len(t.get_text().strip()) >= 5]
        if not tags:
            continue
        texts = [t.get_text().strip() for t in tags]
        if deepl_client:
            try:
                results = deepl_client.translate_text(texts, target_lang="ES")
                for tag, r in zip(tags, results):
                    tag.string = r.text
                item.content = str(soup).encode('utf-8')
                continue
            except Exception:
                pass
        # Fallback Argos
        for tag in tags:
            tag.string = _argos_translate(tag.get_text().strip())
        item.content = str(soup).encode('utf-8')


def show_deepl_notice():
    """Muestra instrucciones de configuración de DeepL si no está activo."""
    if not _has_deepl_key():
        with st.expander("⚠️ Traducción básica activa. Click para mejorar la calidad."):
            st.markdown("""
**DeepL Free** ofrece traducción de calidad profesional — gratis, 500.000 caracteres/mes.

**Setup (5 min):**
1. Regístrate en [deepl.com/pro#developer](https://www.deepl.com/pro#developer)
2. Ve a **Cuenta → API Access** → copia tu clave API (termina en `:fx`)
3. En Streamlit Cloud: **Settings del app → Secrets** → añade:
```toml
DEEPL_API_KEY = "tu-clave-aqui:fx"
```
4. Guarda — el app se redespliega en ~1 min y la traducción mejora notablemente.
""")
    else:
        st.caption("✅ DeepL configurado — traducción de alta calidad")


# ── Extracción de texto ───────────────────────────────────────────────────────

def extract_pdf_text(pdf_path):
    """Extrae texto en bloques (párrafos reales, sin saltos de línea incorrectos)."""
    doc = fitz.open(pdf_path)
    pages_text = []
    for page in doc:
        blocks = page.get_text("blocks")
        blocks_sorted = sorted(
            (b for b in blocks if b[6] == 0 and b[4].strip()),
            key=lambda b: (round(b[1] / 10), b[0])
        )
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
        show_deepl_notice()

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

            msg.text("Leyendo páginas del PDF…")
            prog.progress(15)
            pages_text = extract_pdf_text(tmp)
            os.remove(tmp)

            msg.text("Eliminando cabeceras/pies de página repetidos…")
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
                    ch['content'] = translate_chapter_text(
                        ch['content'],
                        status_fn=lambda s: msg.text(s),
                        label=f"Traduciendo cap. {i+1}/{len(chapters)}"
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
            prog.empty()
            st.error(f"Error: {e}")


# ── Tab 2: MOBI → EPUB ───────────────────────────────────────────────────────
with tab2:
    mobi_file = st.file_uploader("Sube tu MOBI", type=["mobi", "azw", "azw3"])
    mobi_title = st.text_input("Título", placeholder="(opcional)", key="mobi_title")
    mobi_author = st.text_input("Autor", placeholder="(opcional)", key="mobi_author")
    mobi_translate = st.checkbox("Traducir al español (libro en inglés)", key="mobi_trans")
    if mobi_translate:
        show_deepl_notice()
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
                    ch['content'] = translate_chapter_text(
                        ch['content'],
                        status_fn=lambda s: msg3.text(s),
                        label=f"Traduciendo cap. {i+1}/{len(chapters)}"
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
            prog3.empty()
            st.error(f"Error: {e}")


# ── Tab 3: EPUB → Español ────────────────────────────────────────────────────
with tab3:
    epub_file = st.file_uploader("Sube tu EPUB (en inglés)", type=["epub"])
    show_deepl_notice()

    if st.button("🌐 Traducir al español", type="primary", disabled=(epub_file is None)):
        prog2 = st.progress(0)
        msg2 = st.empty()
        try:
            msg2.text("Leyendo EPUB…")
            prog2.progress(5)
            tmp = f'/tmp/{uuid.uuid4()}.epub'
            with open(tmp, 'wb') as f:
                f.write(epub_file.getbuffer())

            book = epub.read_epub(tmp)
            os.remove(tmp)
            items = list(book.get_items_of_type(ebooklib.ITEM_DOCUMENT))

            translate_epub_items(items, status_fn=lambda s: msg2.text(s))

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
            prog2.empty()
            st.error(f"Error: {e}")

st.divider()
st.caption("Los archivos se procesan en el servidor y no se almacenan.")
