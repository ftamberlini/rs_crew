// ── State ────────────────────────────────────────────────────────────────────

let _currentQuery = '';
let _currentPage  = 1;
let _totalResults = 0;
const PER_PAGE    = 20;

const PERSON_PLACEHOLDER = `data:image/svg+xml,${encodeURIComponent(
  '<svg xmlns="http://www.w3.org/2000/svg" width="120" height="160">' +
  '<rect width="120" height="160" fill="#e0ddd8"/>' +
  '<text x="60" y="85" text-anchor="middle" fill="#aaa" font-family="sans-serif" font-size="11">No Photo</text>' +
  '</svg>'
)}`;

const POSTER_PLACEHOLDER = `data:image/svg+xml,${encodeURIComponent(
  '<svg xmlns="http://www.w3.org/2000/svg" width="300" height="450">' +
  '<rect width="300" height="450" fill="#e0ddd8"/>' +
  '<text x="150" y="225" text-anchor="middle" fill="#aaa" font-family="sans-serif" font-size="14">No Poster</text>' +
  '</svg>'
)}`;

// ── DOM refs ──────────────────────────────────────────────────────────────────

const searchInput       = document.getElementById('searchInput');
const btnSearch         = document.getElementById('btnSearch');
const searchMsg         = document.getElementById('searchMsg');
const loadingOverlay    = document.getElementById('loadingOverlay');
const resultsSection    = document.getElementById('resultsSection');
const resultsCount      = document.getElementById('resultsCount');
const resultsBody       = document.getElementById('resultsBody');
const resultsPagination = document.getElementById('resultsPagination');
const personDetail      = document.getElementById('personDetail');
const filmography       = document.getElementById('filmography');

// ── Section toggle (collapse / expand) ───────────────────────────────────────

document.addEventListener('click', e => {
  const btn = e.target.closest('.section-toggle');
  if (!btn) return;
  const content = document.getElementById(btn.dataset.target);
  if (!content) return;
  const collapsed = content.style.display === 'none';
  content.style.display = collapsed ? '' : 'none';
  btn.textContent = collapsed ? '−' : '+';
});

// ── Role chip factory ─────────────────────────────────────────────────────────

const ROLE_CFG = {
  director: { bg: '#dbeafe', color: '#1e40af', border: '#93c5fd', label: 'Director' },
  writer:   { bg: '#f3e8ff', color: '#6d28d9', border: '#c4b5fd', label: 'Writer'   },
  cast:     { bg: '#d1fae5', color: '#065f46', border: '#6ee7b7', label: 'Cast'      },
};

function makeRoleChip(source) {
  const cfg = ROLE_CFG[source] || { bg: '#f4f4f0', color: '#3b3f45', border: '#ddd', label: source };
  const chip = document.createElement('span');
  chip.className = 'role-chip';
  chip.style.cssText = `background:${cfg.bg};color:${cfg.color};border-color:${cfg.border}`;
  chip.textContent = cfg.label;
  return chip;
}

// ── Search ────────────────────────────────────────────────────────────────────

btnSearch.addEventListener('click', () => doSearch(1));
searchInput.addEventListener('keydown', e => { if (e.key === 'Enter') doSearch(1); });

async function doSearch(page) {
  const q = searchInput.value.trim();
  if (!q) { searchInput.focus(); return; }

  _currentQuery = q;
  _currentPage  = page;

  showMsg('');
  loadingOverlay.hidden = false;
  btnSearch.disabled    = true;

  try {
    const res  = await fetch(`/search?q=${encodeURIComponent(q)}&page=${page}&per_page=${PER_PAGE}`);
    const data = await res.json();
    _totalResults = data.total;

    if (data.total === 0) {
      hideResults();
      hideDetail();
      showMsg('No persons found for that search.', 'empty');
      return;
    }

    if (data.total === 1) {
      hideResults();
      await showPersonDetail(data.persons[0].person_id);
      return;
    }

    renderResultsTable(data.persons, data.total, page, data.phonetic ? q : null);
    hideDetail();
  } catch {
    showMsg('Search failed. Please try again.', 'error');
  } finally {
    loadingOverlay.hidden = true;
    btnSearch.disabled    = false;
  }
}

// ── Results table ─────────────────────────────────────────────────────────────

function renderResultsTable(persons, total, page, phoneticQuery = null) {
  resultsBody.innerHTML = '';
  resultsCount.textContent = `${total.toLocaleString()} result${total !== 1 ? 's' : ''}`;

  const phoneticBanner = document.getElementById('phoneticBanner');
  if (phoneticQuery) {
    phoneticBanner.textContent = `Phonetic results for "${phoneticQuery}"`;
    phoneticBanner.hidden = false;
  } else {
    phoneticBanner.hidden = true;
  }

  let activeRow = null;

  persons.forEach(p => {
    const tr = document.createElement('tr');

    // Photo
    const tdPhoto = document.createElement('td');
    const img = document.createElement('img');
    img.className = 'poster-thumb';
    img.src       = p.photo || PERSON_PLACEHOLDER;
    img.alt       = p.name;
    img.loading   = 'lazy';
    img.onerror   = () => { img.onerror = null; img.src = PERSON_PLACEHOLDER; };
    tdPhoto.appendChild(img);

    // Name
    const tdName = document.createElement('td');
    tdName.className   = 'title-cell';
    tdName.textContent = p.name;

    // Role — one chip per role (director / writer / cast)
    const tdRole = document.createElement('td');
    const chipWrap = document.createElement('div');
    chipWrap.style.cssText = 'display:flex;flex-wrap:wrap;gap:0.25rem';
    (p.roles || []).forEach(r => chipWrap.appendChild(makeRoleChip(r.source)));
    tdRole.appendChild(chipWrap);

    // Gender
    const tdGender = document.createElement('td');
    tdGender.className   = 'year-cell';
    tdGender.textContent = p.gender !== 'Unknown' ? p.gender : '';

    // Nationality
    const tdNat = document.createElement('td');
    tdNat.className   = 'year-cell';
    tdNat.textContent = p.nationality;

    // Movie count
    const tdCount = document.createElement('td');
    tdCount.className = 'imdb-cell';
    tdCount.innerHTML = p.movie_count ? `<strong>${p.movie_count}</strong>` : '—';

    tr.append(tdPhoto, tdName, tdRole, tdGender, tdNat, tdCount);

    tr.addEventListener('click', async () => {
      if (activeRow) activeRow.classList.remove('active');
      tr.classList.add('active');
      activeRow = tr;
      await showPersonDetail(p.person_id);
      personDetail.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    });

    resultsBody.appendChild(tr);
  });

  resultsSection.hidden = false;
  renderPagination(total, page);
}

function renderPagination(total, page) {
  const totalPages = Math.ceil(total / PER_PAGE);
  resultsPagination.innerHTML = '';

  if (totalPages <= 1) { resultsPagination.style.display = 'none'; return; }

  resultsPagination.style.display = '';

  const btnPrev = document.createElement('button');
  btnPrev.className   = 'btn btn--sm';
  btnPrev.textContent = '‹ Prev';
  btnPrev.disabled    = page === 1;
  btnPrev.addEventListener('click', () => doSearch(page - 1));

  const info = document.createElement('span');
  info.className   = 'pagination-info';
  info.textContent = `${page} / ${totalPages}  (${total.toLocaleString()} persons)`;

  const btnNext = document.createElement('button');
  btnNext.className   = 'btn btn--sm';
  btnNext.textContent = 'Next ›';
  btnNext.disabled    = page >= totalPages;
  btnNext.addEventListener('click', () => doSearch(page + 1));

  resultsPagination.append(btnPrev, info, btnNext);
}

// ── Person detail ─────────────────────────────────────────────────────────────

async function showPersonDetail(personId) {
  try {
    loadingOverlay.hidden = false;
    const res  = await fetch(`/profile/${encodeURIComponent(personId)}`);
    const data = await res.json();
    if (!data.profile) return;

    populateProfile(data.profile);
    renderFilmography(data.movies);

    personDetail.hidden = false;
    filmography.hidden  = false;

    fetchRatings(data.profile.person_id); // async, populates ratings histogram independently
    fetchDeepFace(data.profile.photo);   // async, populates Deep Face section independently

    const content = document.getElementById('personDetailContent');
    if (content && content.style.display === 'none') {
      content.style.display = '';
      const btn = document.querySelector('.section-toggle[data-target="personDetailContent"]');
      if (btn) btn.textContent = '−';
    }
  } catch { /* ignore */ } finally {
    loadingOverlay.hidden = true;
  }
}

function populateProfile(p) {
  const photoEl     = document.getElementById('personPhoto');
  photoEl.src       = p.photo || PERSON_PLACEHOLDER;
  photoEl.alt       = p.name;
  photoEl.onerror   = () => { photoEl.onerror = null; photoEl.src = PERSON_PLACEHOLDER; };

  const badgeEl     = document.getElementById('personRoleBadge');
  badgeEl.innerHTML = '';
  badgeEl.style.cssText = 'margin-top:0.6rem;display:flex;flex-wrap:wrap;gap:0.25rem';
  const sources = Array.isArray(p.source) ? p.source : (p.source ? [p.source] : []);
  sources.forEach(s => badgeEl.appendChild(makeRoleChip(s)));

  document.getElementById('personName').textContent        = p.name || '—';
  document.getElementById('personGender').textContent      = p.gender !== 'Unknown' ? p.gender : '';
  document.getElementById('personBorn').textContent        = p.birthdate ? formatDate(p.birthdate)
                                                           : p.birthyear  ? `c. ${p.birthyear}` : '';
  document.getElementById('personAge').textContent         = p.age ? `${p.age} years` : '';
  document.getElementById('personBirthplace').textContent  = p.birthlocation  || '';
  document.getElementById('personNationality').textContent = p.nationality || '';
  document.getElementById('personRace').textContent        = p.race        || '';
  document.getElementById('personEthnicity').textContent   = p.ethnicity   || '';
  document.getElementById('personReligion').textContent    = p.religion    || '';

  const bioSection = document.getElementById('personBioSection');
  const bioEl      = document.getElementById('personBio');
  bioEl.innerHTML  = '';

  if (p.biography) {
    bioSection.style.display = '';
    const BIO_LIMIT = 500;
    if (p.biography.length <= BIO_LIMIT) {
      bioEl.textContent = p.biography;
    } else {
      const shortSpan = document.createElement('span');
      shortSpan.textContent = p.biography.slice(0, BIO_LIMIT);

      const restSpan = document.createElement('span');
      restSpan.textContent = p.biography.slice(BIO_LIMIT);
      restSpan.hidden = true;

      const expandBtn = document.createElement('button');
      expandBtn.className   = 'bio-expand-btn';
      expandBtn.textContent = ' …more';
      expandBtn.addEventListener('click', () => {
        restSpan.hidden = false;
        expandBtn.remove();
      });

      bioEl.append(shortSpan, expandBtn, restSpan);
    }
  } else {
    bioSection.style.display = 'none';
  }
}

// ── Ratings histogram ─────────────────────────────────────────────────────────

const ratingsSection = document.getElementById('ratingsSection');

const ROLE_HIST_COLOR = {
  director: '#1e40af',
  writer:   '#6d28d9',
  cast:     '#065f46',
};

async function fetchRatings(personId) {
  ratingsSection.hidden = true;
  if (!personId) return;

  try {
    const res  = await fetch(`/ratings/${encodeURIComponent(personId)}`);
    const data = await res.json();
    if (!data || !Object.keys(data).length) return;

    const grid = document.getElementById('ratingsGrid');
    grid.innerHTML = '';

    ['director', 'writer', 'cast'].forEach(role => {
      const d = data[role];
      if (!d) return;

      const barColor = ROLE_HIST_COLOR[role];

      // Card container
      const card = document.createElement('div');
      card.className = 'ratings-card';

      // Role chip header
      card.appendChild(makeRoleChip(role));

      // Stats row (Avg / Votes / Std)
      const statsRow = document.createElement('div');
      statsRow.className = 'ratings-card-stats';
      [
        { label: 'Avg',   value: d.avg.toFixed(2),         scale: '/ 5' },
        { label: 'Votes', value: d.total.toLocaleString(),  scale: null  },
        { label: 'Std',   value: d.std.toFixed(2),          scale: null  },
      ].forEach(({ label, value, scale }) => {
        const item = document.createElement('div');
        item.className = 'stat-item';

        const lbl = document.createElement('span');
        lbl.className   = 'meta-label';
        lbl.textContent = label;

        const val = document.createElement('span');
        val.className   = 'stat-value';
        val.textContent = value;

        item.append(lbl, val);
        if (scale) {
          const sc = document.createElement('span');
          sc.className   = 'stat-scale';
          sc.textContent = scale;
          item.appendChild(sc);
        }
        statsRow.appendChild(item);
      });
      card.appendChild(statsRow);

      // Histogram bars
      const histEl  = document.createElement('div');
      const maxCnt  = Math.max(...d.histogram.map(h => h.count), 1);

      d.histogram.forEach(({ rating, count }) => {
        const row = document.createElement('div');
        row.className = 'hist-row';

        const lbl = document.createElement('span');
        lbl.className   = 'hist-label';
        lbl.textContent = rating;

        const track = document.createElement('div');
        track.className = 'hist-track';

        const bar = document.createElement('div');
        bar.className        = 'hist-bar';
        bar.style.width      = `${(count / maxCnt) * 100}%`;
        bar.style.background = barColor;

        const cnt = document.createElement('span');
        cnt.className   = 'hist-count';
        cnt.textContent = count || '';

        track.appendChild(bar);
        row.append(lbl, track, cnt);
        histEl.appendChild(row);
      });
      card.appendChild(histEl);
      grid.appendChild(card);
    });

    ratingsSection.hidden = false;
  } catch { /* ignore */ }
}

// ── Deep Face ─────────────────────────────────────────────────────────────────

function _weightsTooltip(obj) {
  if (!obj) return null;
  return Object.entries(obj)
    .sort((a, b) => b[1] - a[1])
    .map(([k, v]) => `${k.charAt(0).toUpperCase() + k.slice(1)}  ${v.toFixed(1)}%`)
    .join('\n');
}

function _setDfValue(id, text, tooltip) {
  const el = document.getElementById(id);
  el.textContent = text || '—';
  if (tooltip) {
    el.className        = 'df-weighted';
    el.dataset.tooltip  = tooltip;
  } else {
    el.className = '';
    delete el.dataset.tooltip;
  }
}

async function fetchDeepFace(photoUrl) {
  const section = document.getElementById('personDeepFaceSection');
  const status  = document.getElementById('dfStatus');
  const grid    = document.getElementById('dfGrid');

  if (!photoUrl) { section.style.display = 'none'; return; }

  section.style.display = '';
  status.textContent    = 'Analyzing…';
  status.style.display  = '';
  grid.style.display    = 'none';

  try {
    const res = await fetch(`/deepface?url=${encodeURIComponent(photoUrl)}`);
    const df  = await res.json();

    if (!df) {
      status.textContent = 'No face detected.';
      return;
    }

    document.getElementById('dfAge').textContent = df.age != null ? `${df.age}` : '—';
    _setDfValue('dfGender',  df.gender  || '—', _weightsTooltip(df.gender_weights));
    _setDfValue('dfRace',    df.race    || '—', _weightsTooltip(df.race_weights));
    _setDfValue('dfEmotion', df.emotion || '—', _weightsTooltip(df.emotion_weights));

    status.style.display = 'none';
    grid.style.display   = '';
  } catch {
    status.textContent = 'Analysis unavailable.';
  }
}

// ── Filmography ───────────────────────────────────────────────────────────────

const FILMS_PER_PAGE = 10;
let _allMovies  = [];
let _filmsPage  = 1;

function renderFilmography(movies) {
  _allMovies = movies || [];
  _filmsPage = 1;
  _renderFilmsPage();
}

function _renderFilmsPage() {
  const countEl = document.getElementById('filmCount');
  const tbody   = document.getElementById('filmsBody');
  tbody.innerHTML = '';

  if (_allMovies.length === 0) {
    countEl.textContent = '';
    tbody.innerHTML = `<tr><td colspan="7" class="tab-loading">No movies found.</td></tr>`;
    document.getElementById('filmsPagination').style.display = 'none';
    return;
  }

  const total      = _allMovies.length;
  const totalPages = Math.ceil(total / FILMS_PER_PAGE);
  const offset     = (_filmsPage - 1) * FILMS_PER_PAGE;
  const page_items = _allMovies.slice(offset, offset + FILMS_PER_PAGE);

  countEl.textContent = `· ${total} movie${total !== 1 ? 's' : ''}`;

  page_items.forEach(m => {
    const tr = document.createElement('tr');

    // Poster
    const tdPoster = document.createElement('td');
    const img = document.createElement('img');
    img.className = 'poster-thumb';
    img.src       = m.poster || POSTER_PLACEHOLDER;
    img.alt       = m.title;
    img.loading   = 'lazy';
    img.onerror   = () => { img.onerror = null; img.src = POSTER_PLACEHOLDER; };
    tdPoster.appendChild(img);

    // Title
    const tdTitle = document.createElement('td');
    tdTitle.className   = 'title-cell';
    tdTitle.textContent = m.title;

    // Year
    const tdYear = document.createElement('td');
    tdYear.className   = 'year-cell';
    tdYear.textContent = m.year;

    // Genre chips (up to 3)
    const tdGenre = document.createElement('td');
    const genres  = (m.genre || '').split(',').map(s => s.trim()).filter(Boolean).slice(0, 3);
    const wrap    = document.createElement('div');
    wrap.className = 'chip-cell';
    genres.forEach(g => {
      const chip = document.createElement('span');
      chip.className   = 'chip chip--genre';
      chip.textContent = g;
      wrap.appendChild(chip);
    });
    tdGenre.appendChild(wrap);

    // Category
    const tdCat = document.createElement('td');
    tdCat.className   = 'year-cell';
    tdCat.textContent = m.category || '';

    // Characters
    const tdChars = document.createElement('td');
    tdChars.className   = 'year-cell';
    tdChars.textContent = m.characters || '';

    // IMDb rating
    const tdImdb = document.createElement('td');
    tdImdb.className = 'imdb-cell';
    if (m.imdb) tdImdb.innerHTML = `<strong>${m.imdb}</strong>/10`;

    tr.append(tdPoster, tdTitle, tdYear, tdGenre, tdCat, tdChars, tdImdb);
    tbody.appendChild(tr);
  });

  _renderFilmsPagination(total, _filmsPage, totalPages);
}

function _renderFilmsPagination(total, page, totalPages) {
  const el = document.getElementById('filmsPagination');

  if (totalPages <= 1) { el.style.display = 'none'; return; }

  el.style.display = '';
  el.innerHTML = '';

  const btnPrev = document.createElement('button');
  btnPrev.className   = 'btn btn--sm';
  btnPrev.textContent = '‹ Prev';
  btnPrev.disabled    = page === 1;
  btnPrev.addEventListener('click', () => {
    _filmsPage--;
    _renderFilmsPage();
    filmography.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
  });

  const info = document.createElement('span');
  info.className   = 'pagination-info';
  info.textContent = `${page} / ${totalPages}  (${total} movies)`;

  const btnNext = document.createElement('button');
  btnNext.className   = 'btn btn--sm';
  btnNext.textContent = 'Next ›';
  btnNext.disabled    = page >= totalPages;
  btnNext.addEventListener('click', () => {
    _filmsPage++;
    _renderFilmsPage();
    filmography.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
  });

  el.append(btnPrev, info, btnNext);
}

// ── Utilities ─────────────────────────────────────────────────────────────────

function formatDate(raw) {
  if (!raw) return '';
  const d = new Date(raw + 'T00:00:00');
  if (isNaN(d)) return raw;
  const dd  = String(d.getUTCDate()).padStart(2, '0');
  const mmm = d.toLocaleString('en', { month: 'short', timeZone: 'UTC' });
  return `${dd} ${mmm} ${d.getUTCFullYear()}`;
}

function showMsg(text, type = 'error') {
  if (!text) { searchMsg.style.display = 'none'; return; }
  searchMsg.className   = `msg-box msg-box--${type}`;
  searchMsg.textContent = text;
  searchMsg.style.display = '';
}

function hideResults() {
  resultsSection.hidden = true;
  document.getElementById('phoneticBanner').hidden = true;
}

function hideDetail() {
  personDetail.hidden   = true;
  ratingsSection.hidden = true;
  filmography.hidden    = true;
  document.getElementById('personDeepFaceSection').style.display = 'none';
}
