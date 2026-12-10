const $ = id => document.getElementById(id);
const money = new Intl.NumberFormat('pt-BR', {style:'currency', currency:'BRL'});
const percent = new Intl.NumberFormat('vi-VN', {style:'percent'});
const stateLabels = {idle:'Chờ hồ sơ', running:'Đang điều tra', done:'Hoàn tất', error:'Gặp lỗi'};
const eventLabels = {case_received:'Nhận hồ sơ', task_assigned:'Giao việc',
  tool_result_consumed:'Sử dụng evidence', handoff:'Bàn giao', verification_completed:'Kiểm chứng',
  case_finalized:'Chốt hồ sơ'};
const calls = new Map(), messages = new Map();
let state = {status:'idle', timeline:[], output:null};
let threadId = null, busy = false;

function updateState() {
  $('status').textContent = stateLabels[state.status] ?? state.status;
  $('status').dataset.state = state.status;
  $('issue').textContent = state.output?.assessment.primary_issue ?? '—';
  $('refund').textContent = state.output ? money.format(state.output.financial_resolution.recommended_refund_brl) : '—';
  $('confidence').textContent = state.output ? percent.format(state.output.assessment.confidence) : '—';
  $('empty').hidden = state.timeline.length > 0;
  $('start').disabled = busy;
  $('case-id').disabled = busy;
  $('question').disabled = busy || !state.output;
  $('send').disabled = busy || !state.output;
}

function timelineRow(event) {
  const row = document.createElement('li'), label = document.createElement('strong');
  label.textContent = (eventLabels[event.event_type] ?? event.event_type) + ' · ' + event.actor;
  const detail = document.createElement('small');
  detail.textContent = [event.target, event.decision_code ?? event.tool_name, event.occurred_at]
    .filter(Boolean).join(' · ');
  row.append(label, detail);
  $('timeline').append(row);
}

function applyDelta(delta) {
  for (const patch of delta) {
    if (patch.op === 'add' && patch.path === '/timeline/-') {
      state.timeline.push(patch.value);
      timelineRow(patch.value);
    } else if (patch.op === 'replace' && ['/output', '/status'].includes(patch.path)) {
      state[patch.path.slice(1)] = patch.value;
    } else {
      throw new Error('Gặp bản cập nhật trạng thái chưa hỗ trợ.');
    }
  }
  updateState();
}

function appendMessage(role, text = '') {
  const item = document.createElement('article');
  item.className = 'message ' + role;
  const speaker = document.createElement('strong'), body = document.createElement('p');
  speaker.className = 'speaker';
  speaker.textContent = role === 'user' ? 'Bạn' : 'Agent';
  body.textContent = text;
  item.append(speaker, body);
  $('messages').append(item);
  $('messages').scrollTop = $('messages').scrollHeight;
  return body;
}

function updateCall(id) {
  const call = calls.get(id);
  const suffix = call.retries ? ' · ' + call.retries + ' retry' : '';
  call.row.textContent = call.name + (call.done ? ' · xong' : ' · đang gọi') + suffix;
  call.row.className = call.retries ? 'badge retry' : '';
  const retries = [...calls.values()].reduce((total, item) => total + item.retries, 0);
  $('retry-count').textContent = retries + ' retry';
  $('retry-count').classList.toggle('retry', retries > 0);
}

function handle(event) {
  switch (event.type) {
    case 'STATE_SNAPSHOT':
      state = event.snapshot;
      $('timeline').replaceChildren();
      state.timeline.forEach(timelineRow);
      updateState();
      break;
    case 'STATE_DELTA':
      applyDelta(event.delta);
      break;
    case 'TOOL_CALL_START': {
      const row = document.createElement('li');
      $('tools').append(row);
      calls.set(event.toolCallId, {row, name:event.toolCallName, retries:0, done:false});
      updateCall(event.toolCallId);
      break;
    }
    case 'CUSTOM':
      if (event.name === 'MCP_RETRY' && calls.has(event.value.toolCallId)) {
        calls.get(event.value.toolCallId).retries = event.value.attempt - 1;
        updateCall(event.value.toolCallId);
      }
      break;
    case 'TOOL_CALL_RESULT':
      if (calls.has(event.toolCallId)) {
        const call = calls.get(event.toolCallId);
        call.done = true;
        call.row.title = JSON.parse(event.content).evidence_ref ?? '';
        updateCall(event.toolCallId);
      }
      break;
    case 'TEXT_MESSAGE_START':
      messages.set(event.messageId, appendMessage('assistant'));
      break;
    case 'TEXT_MESSAGE_CONTENT': {
      const body = messages.get(event.messageId);
      if (body) body.textContent += event.delta;
      $('messages').scrollTop = $('messages').scrollHeight;
      break;
    }
    case 'TEXT_MESSAGE_END':
      messages.delete(event.messageId);
      break;
    case 'RUN_ERROR':
      $('error').textContent = event.message;
      $('error').hidden = false;
      break;
  }
}

async function readEvents(response, onEvent) {
  if (!response.ok || !response.body) throw new Error('Không mở được luồng điều tra.');
  const reader = response.body.getReader(), decoder = new TextDecoder();
  let buffer = '', terminal = false;
  try {
    while (true) {
      const {value, done} = await reader.read();
      buffer += decoder.decode(value, {stream:!done});
      let separator;
      while ((separator = /\r?\n\r?\n/.exec(buffer))) {
        const frame = buffer.slice(0, separator.index);
        buffer = buffer.slice(separator.index + separator[0].length);
        const data = frame.split(/\r?\n/).filter(line => line.startsWith('data:'))
          .map(line => line.slice(5).replace(/^ /, '')).join('\n');
        if (!data) continue;
        const event = JSON.parse(data);
        onEvent(event);
        terminal ||= ['RUN_FINISHED', 'RUN_ERROR'].includes(event.type);
      }
      if (done) break;
    }
    if (!terminal) throw new Error('Luồng kết thúc giữa chừng.');
  } finally {
    reader.releaseLock();
  }
}

async function run(forwardedProps, messages_) {
  busy = true;
  $('error').hidden = true;
  updateState();
  try {
    const response = await fetch('/run', {
      method:'POST',
      headers:{'Content-Type':'application/json', 'Accept':'text/event-stream'},
      body:JSON.stringify({
        threadId, runId:crypto.randomUUID(), messages:messages_, state:{}, tools:[],
        context:[], forwardedProps
      })
    });
    await readEvents(response, handle);
  } catch (error) {
    if (forwardedProps.caseId) state.status = 'error';
    $('error').textContent = error.message;
    $('error').hidden = false;
  } finally {
    if (forwardedProps.caseId && state.status === 'running') state.status = 'error';
    busy = false;
    updateState();
  }
}

$('case-form').addEventListener('submit', async event => {
  event.preventDefault();
  threadId = crypto.randomUUID();
  state = {status:'running', timeline:[], output:null};
  calls.clear();
  messages.clear();
  $('timeline').replaceChildren();
  $('tools').replaceChildren();
  $('messages').replaceChildren();
  $('retry-count').textContent = '0 retry';
  $('retry-count').classList.remove('retry');
  updateState();
  await run({caseId:$('case-id').value.trim()}, []);
});

$('chat-form').addEventListener('submit', async event => {
  event.preventDefault();
  const question = $('question').value.trim();
  if (!question || busy || !state.output) return;
  $('question').value = '';
  appendMessage('user', question);
  await run({}, [{id:crypto.randomUUID(), role:'user', content:question}]);
});

fetch('/cases').then(response => {
  if (!response.ok) throw new Error('Không tải được danh sách hồ sơ.');
  return response.json();
}).then(data => {
  for (const id of data.case_ids) $('cases').append(new Option(id, id));
  if (data.case_ids.length) $('case-id').value = data.case_ids[0];
}).catch(error => {
  $('error').textContent = error.message;
  $('error').hidden = false;
});
