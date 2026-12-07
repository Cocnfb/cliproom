const $ = (selector) => document.querySelector(selector);
const formatTime = (seconds) => {
  const value = Math.floor(seconds);
  return `${Math.floor(value / 60)}:${String(value % 60).padStart(2, '0')}`;
};
const formatSize = (bytes) => bytes >= 1024 ** 3 ? `${(bytes / 1024 ** 3).toFixed(1)} ГБ` : `${(bytes / 1024 ** 2).toFixed(1)} МБ`;
let selectedFile = null;
let previewURL = null;
let pollTimer = null;
let currentJob = null;
let busy = false;
let pollFailures = 0;
let toastTimer = null;

function toast(message) {
  $('#toast').textContent = message;
  $('#toast').hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { $('#toast').hidden = true; }, 5000);
}

function showError(message) {
  $('#form-error').textContent = message;
  $('#form-error').hidden = !message;
}

async function getJSON(url) {
  const response = await fetch(url, { cache: 'no-store' });
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || 'Не удалось связаться с сервером');
  return data;
}

function setBusy(value) {
  busy = value;
  $('#editor-fields').disabled = value;
  $('#submit-button span').textContent = value ? 'Обрабатываем видео…' : 'Создать клипы';
  $('#dropzone').setAttribute('aria-disabled', String(value));
  $('#dropzone').tabIndex = value ? -1 : 0;
}

function selectFile(file) {
  if (busy || !file) return;
  if (file.size > 4 * 1024 ** 3) return showError('Файл больше 4 ГБ. Разделите запись на части и загрузите одну из них.');
  if (!file.size) return showError('Этот файл пустой. Выберите другое видео.');
  if (!/\.(mp4|mov|mkv|webm|m4v|avi)$/i.test(file.name) && !file.type.startsWith('video/')) return showError('Выберите видео в формате MP4, MOV, MKV или WebM.');
  selectedFile = file;
  showError('');
  $('#file-name').textContent = file.name;
  $('#file-size').textContent = formatSize(file.size);
  $('#selected-file').hidden = false;
  $('#upload-label').textContent = 'Видео выбрано. Ловим моменты?';
  $('#upload-description').textContent = 'Можно перетащить другое видео, чтобы заменить';
  if (previewURL) URL.revokeObjectURL(previewURL);
  previewURL = URL.createObjectURL(file);
  $('#source-preview').src = previewURL;
  $('#source-preview').hidden = false;
  $('#empty-preview').hidden = true;
}

$('#file-input').addEventListener('change', (event) => selectFile(event.target.files[0]));
$('#source-preview').addEventListener('error', () => {
  $('#source-preview').hidden = true;
  $('#empty-preview').hidden = false;
  if (selectedFile) toast('Браузер не может показать исходник. Попробуем обработать его через FFmpeg.');
});
$('#remove-file').addEventListener('click', () => {
  selectedFile = null;
  $('#file-input').value = '';
  $('#selected-file').hidden = true;
  $('#upload-label').textContent = 'Перетащи сюда свой стрим';
  $('#upload-description').replaceChildren(document.createTextNode('или '));
  const link = document.createElement('span');
  link.className = 'upload-link';
  link.textContent = 'выбери видео на компьютере';
  $('#upload-description').append(link);
  $('#source-preview').pause();
  $('#source-preview').removeAttribute('src');
  $('#source-preview').load();
  $('#source-preview').hidden = true;
  $('#empty-preview').hidden = false;
  if (previewURL) URL.revokeObjectURL(previewURL);
  previewURL = null;
});
$('#dropzone').addEventListener('keydown', (event) => {
  if (!busy && (event.key === 'Enter' || event.key === ' ')) {
    event.preventDefault();
    $('#file-input').click();
  }
});
['dragenter', 'dragover'].forEach((name) => $('#dropzone').addEventListener(name, (event) => {
  event.preventDefault();
  if (!busy) $('#dropzone').classList.add('dragover');
}));
['dragleave', 'drop'].forEach((name) => $('#dropzone').addEventListener(name, (event) => {
  event.preventDefault();
  $('#dropzone').classList.remove('dragover');
  if (name === 'drop') selectFile(event.dataTransfer.files[0]);
}));
// Prevent an accidental drop outside the upload panel from navigating away.
window.addEventListener('dragover', (event) => event.preventDefault());
window.addEventListener('drop', (event) => event.preventDefault());

document.querySelectorAll('input[name="format"]').forEach((input) => input.addEventListener('change', () => {
  const landscape = input.value === 'landscape';
  $('#preview-frame').classList.toggle('is-landscape', landscape);
  $('#aspect-tag').textContent = landscape ? '16:9' : '9:16';
  $('.preview-footer strong').textContent = 'Весь кадр останется на месте';
  $('.preview-footer p').lastChild.textContent = landscape ? 'Широкий формат с сохранением пропорций.' : 'Вертикальный фон заполним размытием.';
}));

function setProgress(percent, message) {
  $('#processing').hidden = false;
  $('#progress-number').textContent = `${percent}%`;
  $('#progress-fill').style.width = `${percent}%`;
  $('#progress-track').setAttribute('aria-valuenow', String(percent));
  $('#progress-message').textContent = message;
}

function uploadVideo(file, parameters) {
  return new Promise((resolve, reject) => {
    const request = new XMLHttpRequest();
    request.open('POST', `/api/jobs?${parameters}`);
    request.timeout = 30 * 60 * 1000;
    request.setRequestHeader('Content-Type', 'application/octet-stream');
    request.setRequestHeader('X-File-Name', encodeURIComponent(file.name));
    request.upload.onprogress = (event) => {
      if (event.lengthComputable) {
        const progress = Math.round(event.loaded / event.total * 100);
        setProgress(0, progress === 100 ? 'Видео передано. Проверяем файл…' : `Загрузка видео: ${progress}%`);
      }
    };
    request.onload = () => {
      let data;
      try { data = JSON.parse(request.responseText); } catch { return reject(new Error('Сервер вернул непонятный ответ. Повторите загрузку.')); }
      if (request.status < 200 || request.status >= 300) return reject(new Error(data.error || 'Не удалось загрузить видео'));
      resolve(data);
    };
    request.onerror = () => reject(new Error('Нет связи с локальным сервером. Проверьте, что server.py запущен.'));
    request.ontimeout = () => reject(new Error('Время загрузки истекло. Попробуйте видео меньшего размера.'));
    request.send(file);
  });
}

$('#clip-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  if (busy) return;
  if (!selectedFile) {
    showError('Сначала выберите запись стрима на компьютере.');
    $('#dropzone').focus();
    return;
  }
  clearTimeout(pollTimer);
  $('#source-preview').pause();
  showError('');
  $('#results').hidden = true;
  $('#retry-button').hidden = true;
  $('#processing-title').textContent = 'Собираем твои клипы';
  setBusy(true);
  setProgress(0, 'Загружаем запись…');
  const parameters = new URLSearchParams({ duration: $('#duration').value, count: $('#count').value, format: $('input[name="format"]:checked').value });
  try {
    const job = await uploadVideo(selectedFile, parameters);
    currentJob = job.id;
    pollFailures = 0;
    await pollJob();
    loadProjects();
  } catch (error) {
    setBusy(false);
    $('#processing').hidden = true;
    showError(error.message);
  }
});

function renderClips(job) {
  const grid = $('#clips-grid');
  // Do not replace videos while the user is watching an already rendered clip.
  if (grid.dataset.job === job.id && Number(grid.dataset.count) === job.clips.length) return;
  grid.replaceChildren();
  grid.dataset.job = job.id;
  grid.dataset.count = String(job.clips.length);
  $('#results').hidden = !job.clips.length;
  $('#results-description').textContent = `${job.clips.length} ${job.clips.length === 1 ? 'клип' : job.clips.length < 5 ? 'клипа' : 'клипов'} · ${job.format === 'portrait' ? '720 × 1280' : '1280 × 720'} · MP4`;
  for (const clip of job.clips) {
    const card = document.createElement('article');
    card.className = `clip-card ${job.format === 'landscape' ? 'landscape' : ''}`;
    const video = document.createElement('video');
    video.src = clip.url;
    video.controls = true;
    video.playsInline = true;
    video.preload = 'metadata';
    video.setAttribute('aria-label', `${clip.name}, начало ${formatTime(clip.start)}`);
    const body = document.createElement('div');
    body.className = 'clip-card-body';
    const header = document.createElement('div');
    header.className = 'clip-card-header';
    const title = document.createElement('h3');
    title.textContent = clip.name;
    const duration = document.createElement('span');
    duration.className = 'clip-duration';
    duration.textContent = formatTime(clip.duration);
    header.append(title, duration);
    const info = document.createElement('p');
    info.textContent = `${formatTime(clip.start)} – ${formatTime(clip.start + clip.duration)} · ${formatSize(clip.bytes)}`;
    const download = document.createElement('a');
    download.className = 'download-button';
    download.href = clip.url;
    download.download = `cliproom-${job.id.slice(0, 6)}-${clip.name.replace('Момент ', '')}.mp4`;
    download.innerHTML = '<svg aria-hidden="true"><use href="#i-download"/></svg><span>Скачать MP4</span>';
    body.append(header, info, download);
    card.append(video, body);
    grid.append(card);
  }
  if (job.method === 'even') $('.results-hint').textContent = 'В записи нет звука или он слишком тихий. Фрагменты выбраны равномерно по видео. Посмотри их перед публикацией.';
  else $('.results-hint').textContent = 'Посмотри клипы перед публикацией: громкая реакция не всегда означает законченный сюжет.';
}

async function pollJob() {
  clearTimeout(pollTimer);
  if (!currentJob) return;
  try {
    const job = await getJSON(`/api/jobs/${currentJob}`);
    pollFailures = 0;
    $('#retry-button').hidden = true;
    setProgress(job.progress, job.message);
    renderClips(job);
    if (job.status === 'done') {
      setBusy(false);
      $('#processing-title').textContent = 'Готово. Забирай свои моменты.';
      await loadProjects();
    } else if (job.status === 'error') {
      setBusy(false);
      $('#processing-title').textContent = 'Не получилось обработать видео';
      showError(job.message);
      await loadProjects();
    } else {
      setBusy(true);
      pollTimer = setTimeout(pollJob, 1500);
    }
  } catch (error) {
    pollFailures += 1;
    if (pollFailures < 4) pollTimer = setTimeout(pollJob, 2000);
    else {
      $('#progress-message').textContent = 'Потеряна связь с сервером. Обработка может продолжаться — проверь статус после восстановления связи.';
      $('#retry-button').hidden = false;
    }
  }
}
$('#retry-button').addEventListener('click', () => { pollFailures = 0; pollJob(); });

function showView(view) {
  $('#studio-view').hidden = view !== 'studio';
  $('#projects-view').hidden = view !== 'projects';
  $('#page-label').textContent = view === 'studio' ? 'Новый проект' : 'Мои проекты';
  document.querySelectorAll('[data-view]').forEach((button) => {
    const active = button.dataset.view === view;
    button.classList.toggle('active', active);
    if (active) button.setAttribute('aria-current', 'page');
    else button.removeAttribute('aria-current');
  });
  if (view === 'projects') loadProjects();
}
document.querySelectorAll('[data-view]').forEach((button) => button.addEventListener('click', () => showView(button.dataset.view)));

async function loadProjects() {
  try {
    const { jobs } = await getJSON('/api/jobs');
    $('#project-count').textContent = String(jobs.length);
    const list = $('#projects-list');
    list.replaceChildren();
    if (!jobs.length) {
      list.innerHTML = '<div class="empty-projects"><svg aria-hidden="true"><use href="#i-film"/></svg><h2>Здесь будут твои проекты</h2><p>Начни с первой записи стрима.</p><button class="primary-button" type="button">Создать первый проект ↗</button></div>';
      list.querySelector('button').addEventListener('click', () => showView('studio'));
    }
    for (const job of jobs) {
      const row = document.createElement('button');
      row.className = 'project-row';
      row.innerHTML = '<svg aria-hidden="true"><use href="#i-film"/></svg><span class="project-info"><strong></strong><small></small></span><span class="project-status"></span>';
      row.querySelector('strong').textContent = job.name;
      row.querySelector('small').textContent = `${new Date(job.created * 1000).toLocaleString('ru-RU', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' })} · ${job.clips.length} клип(ов)${job.duration ? ` · исходник ${formatTime(job.duration)}` : ''}`;
      row.querySelector('.project-status').textContent = job.status === 'done' ? 'Готово ↗' : job.status === 'error' ? 'Ошибка ↗' : 'В работе ↗';
      row.addEventListener('click', () => {
        if (busy && currentJob && currentJob !== job.id) return toast('Дождись текущей обработки, чтобы открыть другой проект.');
        currentJob = job.id;
        pollFailures = 0;
        showView('studio');
        pollJob();
        setTimeout(() => $('#processing').scrollIntoView({ behavior: 'smooth', block: 'start' }), 50);
      });
      list.append(row);
    }
    return jobs;
  } catch {
    $('#projects-list').innerHTML = '<div class="empty-projects"><h2>Нет связи с сервером</h2><p>Проверь, что server.py запущен, и открой «Мои проекты» снова.</p></div>';
    return [];
  }
}

function openDialog(id) { $(id).showModal(); }
$('#guide-button').addEventListener('click', () => openDialog('#guide-dialog'));
$('#method-button').addEventListener('click', () => openDialog('#guide-dialog'));
$('#plans-button').addEventListener('click', () => openDialog('#plans-dialog'));
$('#mobile-plans').addEventListener('click', () => openDialog('#plans-dialog'));
$('#mobile-guide').addEventListener('click', () => openDialog('#guide-dialog'));
document.querySelectorAll('.close-dialog').forEach((button) => button.addEventListener('click', () => button.closest('dialog').close()));
document.querySelectorAll('dialog').forEach((dialog) => dialog.addEventListener('click', (event) => {
  if (event.target !== dialog) return;
  const rect = dialog.getBoundingClientRect();
  if (event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom) dialog.close();
}));
$('#try-studio').addEventListener('click', () => { $('#plans-dialog').close(); showView('studio'); $('#dropzone').focus(); });

// A fixed waveform is an illustration, never presented as analysis of an upload.
const heights = [5, 9, 6, 14, 10, 22, 15, 30, 21, 34, 18, 26, 12, 20, 9, 14, 6, 11, 5];
for (const height of heights) {
  const bar = document.createElement('i');
  bar.style.height = `${height}px`;
  $('.mini-wave').append(bar);
}

(async () => {
  const jobs = await loadProjects();
  const active = jobs.find((job) => !['done', 'error'].includes(job.status));
  if (active) {
    currentJob = active.id;
    setBusy(true);
    pollJob();
  }
})();
