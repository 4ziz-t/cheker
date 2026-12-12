import { useCallback, useEffect, useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router-dom';
import { domainsApi, eventsApi, investigationsApi, settingsApi } from '../api/index.js';
import AtlasResult from '../components/AtlasResult.jsx';
import T800Result from '../components/T800Result.jsx';
import Badge, { DomainStatusBadge } from '../components/Badge.jsx';
import EventItem from '../components/EventItem.jsx';
import InvestigationList from '../components/InvestigationList.jsx';
import {
  IconArrowLeft,
  IconDown,
  IconEdit,
  IconEye,
  IconPlus,
  IconRefresh,
  IconScan,
  IconSwap,
  IconTrash,
  IconUp,
} from '../components/Icons.jsx';
import Modal, { ConfirmModal } from '../components/Modal.jsx';
import PageHeader, { EmptyState, ErrorBox } from '../components/PageHeader.jsx';
import Spinner from '../components/Spinner.jsx';
import { useToast } from '../components/Toast.jsx';
import Toggle from '../components/Toggle.jsx';
import usePolling from '../hooks/usePolling.js';
import { CHECKER_TITLES, describeCheck, formatDateTime, formatRelative, ipState, isIPv4, parseIpList } from '../utils/format.js';
import '../styles/domains.css';

/**
 * Ответы источников по IP. Галочкой выбирается, какие проверки решают судьбу именно этого IP
 * (например, если один источник ошибочно видит бан, а сервер на деле работает).
 */
/** Строка переключателя: иконка, название, переключатель справа. child — вложенная (под родительской). */
function SwitchRow({ icon: Icon, label, checked, disabled, onChange, child }) {
  return (
    <label className={`switch-row ${child ? 'switch-row--child' : ''} ${checked ? 'is-on' : ''} ${disabled ? 'is-disabled' : ''}`}>
      <span className="switch-row__icon">
        <Icon size={17} />
      </span>
      <span className="switch-row__label">{label}</span>
      <span className="toggle">
        <input type="checkbox" checked={!!checked} disabled={disabled} onChange={(e) => onChange(e.target.checked)} />
        <span className="toggle__track">
          <span className="toggle__thumb" />
        </span>
      </span>
    </label>
  );
}

function IpDetails({ ip, checkers, defaults, saving, onChange }) {
  const details = ip.details || {};
  // только источники, включённые в настройках (defaults): выключенные нигде не показываются
  const names = checkers.map((c) => c.name).filter((n) => defaults.includes(n));
  const own = Array.isArray(ip.checkers) ? ip.checkers.filter((n) => names.includes(n)) : [];
  const custom = own.length > 0;
  const observation = new Set(checkers.filter((c) => c.observation_only).map((c) => c.name));
  const active = custom ? own : defaults;
  if (!names.length) return null;
  const title = (n) => checkers.find((c) => c.name === n)?.title || CHECKER_TITLES[n] || n;

  const toggle = (name, on) => {
    if (observation.has(name)) return; // T-800 и др. — всегда, только наблюдение
    const next = on ? [...active, name] : active.filter((n) => n !== name);
    const voting = next.filter((n) => !observation.has(n));
    if (!voting.length) {
      onChange(null, 'Оставьте хотя бы одну обычную проверку');
      return;
    }
    const ordered = names.filter((n) => next.includes(n) || observation.has(n));
    const same = ordered.length === defaults.length && ordered.every((n) => defaults.includes(n));
    onChange(same ? null : ordered);
  };

  const verdict = (d) => {
    if (!d) return { tone: 'muted', label: 'не проверялся' };
    if (d.error && d.blocked == null) return { tone: 'warn', label: 'ошибка' };
    if (d.blocked === true) return { tone: 'bad', label: 'в бане' };
    if (d.blocked === false) return { tone: 'ok', label: 'доступен' };
    return { tone: 'muted', label: 'нет ответа' };
  };
  // describeCheck начинается с «Название: …» — название показываем отдельно
  const summary = (name, d) => {
    const text = describeCheck(name, d);
    const prefix = `${CHECKER_TITLES[name] || name}: `;
    return text.startsWith(prefix) ? text.slice(prefix.length) : text;
  };

  return (
    <div className={`ip-checks ${custom ? 'is-custom' : ''} ${saving ? 'is-saving' : ''}`}>
      <div className="ip-checks__head">
        <span className="ip-checks__title">Проверки для этого IP</span>
        <span className={`ip-checks__mode ${custom ? 'ip-checks__mode--custom' : ''}`}>
          {custom ? 'свои' : 'как в настройках'}
        </span>
        {saving && <Spinner size={14} />}
        {custom && (
          <button type="button" className="ip-checks__reset" disabled={saving} onClick={() => onChange(null)}>
            сбросить
          </button>
        )}
      </div>
      <div className="ip-checks__list">
        {names.map((name) => {
          const d = details[name];
          const isObs = observation.has(name);
          const on = isObs || active.includes(name);
          const v = verdict(d);
          return (
            <label key={name} className={`ip-check ip-check--${v.tone} ${on ? 'is-on' : 'is-off'}`}>
              <input
                type="checkbox"
                className="ip-check__input"
                checked={on}
                disabled={saving || isObs}
                onChange={(e) => toggle(name, e.target.checked)}
              />
              <span className="ip-check__box" aria-hidden="true">
                <svg viewBox="0 0 16 16" width="12" height="12">
                  <path d="M3.5 8.5l3 3 6-7" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" />
                </svg>
              </span>
              <span className="ip-check__main">
                <span className="ip-check__top">
                  <b className="ip-check__name">{title(name)}</b>
                  <span className={`ip-check__verdict ip-check__verdict--${v.tone}`}>{v.label}</span>
                  {isObs && <span className="ip-check__off">только наблюдение</span>}
                  {!on && !isObs && <span className="ip-check__off">не учитывается</span>}
                  {d?.stale && <span className="ip-check__stale">прошлая проверка</span>}
                </span>
                <span className="ip-check__text">
                  {name === 'atlas' && d && !d.error && d.status ? (
                    <AtlasResult d={d} compact />
                  ) : name === 't800' && d && !d.error && Array.isArray(d.points) ? (
                    <T800Result d={d} compact />
                  ) : d ? (
                    summary(name, d)
                  ) : (
                    'этим источником IP ещё не проверялся'
                  )}
                </span>
              </span>
            </label>
          );
        })}
      </div>
      <p className="ip-checks__hint">
        Итог — большинством отмеченных проверок (при равенстве решает верхняя).
        {!custom && ' Снимите галочку, чтобы для этого IP не учитывать источник.'}
      </p>
    </div>
  );
}

function BulkEditModal({ ips, onClose, onSave }) {
  const [text, setText] = useState(ips.map((i) => i.ip).join('\n'));
  const [busy, setBusy] = useState(false);
  const { valid, invalid } = parseIpList(text);

  const save = async () => {
    setBusy(true);
    try {
      await onSave(valid);
      onClose();
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal
      title="Список IP"
      onClose={onClose}
      footer={
        <>
          <button type="button" className="btn btn--ghost" onClick={onClose}>
            Отмена
          </button>
          <button type="button" className="btn btn--primary" onClick={save} disabled={busy || invalid.length > 0}>
            {busy ? 'Сохраняю…' : 'Сохранить'}
          </button>
        </>
      }
    >
      <div className="form">
        <textarea
          className="input mono"
          rows={10}
          value={text}
          onChange={(e) => setText(e.target.value)}
          spellCheck={false}
        />
        <span className="field__hint">
          Порядок строк = порядок переключения. Распознано: {valid.length}
          {invalid.length > 0 && <span className="text-bad"> · ошибочные: {invalid.join(', ')}</span>}
        </span>
      </div>
    </Modal>
  );
}

export default function DomainDetail() {
  const { id } = useParams();
  const navigate = useNavigate();
  const toast = useToast();

  const loadDomain = useCallback(() => domainsApi.get(id), [id]);
  const { data: domain, setData: setDomain, error, loading, reload } = usePolling(loadDomain, 20000, [id]);

  const loadEvents = useCallback(
    () => (domain ? eventsApi.list({ domain: domain.name, limit: 20 }) : Promise.resolve(null)),
    [domain?.name],
  );
  const { data: events, reload: reloadEvents } = usePolling(loadEvents, 30000, [domain?.name]);

  const loadInvestigations = useCallback(() => investigationsApi.list({ domain_id: id, limit: 5 }), [id]);
  const { data: investigations, reload: reloadInvestigations } = usePolling(loadInvestigations, 20000, [id]);
  const [startingInv, setStartingInv] = useState(false);

  const [checking, setChecking] = useState(false);
  const [newIp, setNewIp] = useState('');
  const [bulk, setBulk] = useState(false);
  const [confirm, setConfirm] = useState(null); // {kind, ip}
  const [busy, setBusy] = useState(false);
  const [notes, setNotes] = useState(null);
  const [port, setPort] = useState(null);
  const [checkingIp, setCheckingIp] = useState('');
  const [savingChecks, setSavingChecks] = useState('');
  const [checkerMeta, setCheckerMeta] = useState({ list: [], defaults: [] });
  // есть ли домен в Cloudflare: «Назначить» показываем только тогда (null — ещё узнаём)
  const [cf, setCf] = useState(null);

  useEffect(() => {
    let alive = true;
    setCf(null);
    domainsApi
      .cloudflare(id)
      .then((r) => alive && setCf(r))
      .catch((e) => alive && setCf({ available: false, reason: e.message }));
    return () => {
      alive = false;
    };
  }, [id]);

  useEffect(() => {
    settingsApi
      .get()
      .then((s) => setCheckerMeta({ list: s.checkers || [], defaults: s.values?.enabled_checkers || [] }))
      .catch(() => {});
  }, []);

  if (loading && !domain) {
    return (
      <div className="page-loading">
        <Spinner size={28} />
      </div>
    );
  }
  if (!domain) {
    return (
      <div className="page">
        <ErrorBox error={error || new Error('Домен не найден')} onRetry={reload} />
        <Link to="/domains" className="btn btn--ghost">
          К списку доменов
        </Link>
      </div>
    );
  }

  const apply = (updated) => {
    setDomain(updated);
    reloadEvents();
  };

  const run = async (fn, okText) => {
    setBusy(true);
    try {
      const res = await fn();
      if (res) apply(res);
      if (okText) toast.success(okText);
      return true;
    } catch (e) {
      toast.error(e.message);
      return false;
    } finally {
      setBusy(false);
    }
  };

  const ipList = domain.ips.map((i) => i.ip);
  const saveIps = (ips, okText) => run(() => domainsApi.setIps(domain.id, ips), okText);

  const move = (index, dir) => {
    const next = [...ipList];
    const target = index + dir;
    if (target < 0 || target >= next.length) return;
    [next[index], next[target]] = [next[target], next[index]];
    saveIps(next);
  };

  const addIp = async (e) => {
    e.preventDefault();
    const ip = newIp.trim();
    if (!isIPv4(ip)) {
      toast.error('Некорректный IPv4');
      return;
    }
    if (ipList.includes(ip)) {
      toast.error('Этот IP уже в списке');
      return;
    }
    if (await saveIps([...ipList, ip], `IP ${ip} добавлен`)) setNewIp('');
  };

  const checkNow = async () => {
    setChecking(true);
    try {
      apply(await domainsApi.check(domain.id));
      toast.success('Проверка завершена');
    } catch (e) {
      toast.error(e.message);
    } finally {
      setChecking(false);
    }
  };

  const doConfirm = async () => {
    const { kind, ip } = confirm;
    let ok = true;
    if (kind === 'switch') {
      ok = await run(() => domainsApi.switchIp(domain.id, ip), `A-запись изменена на ${ip}`);
    } else if (kind === 'remove') {
      ok = await saveIps(ipList.filter((x) => x !== ip), `IP ${ip} удалён`);
    } else if (kind === 'delete') {
      setBusy(true);
      try {
        await domainsApi.remove(domain.id);
        toast.success(`Домен ${domain.name} удалён`);
        navigate('/domains');
        return;
      } catch (e) {
        toast.error(e.message);
        ok = false;
      } finally {
        setBusy(false);
      }
    }
    if (ok) setConfirm(null);
  };

  const confirmProps = (() => {
    if (!confirm) return null;
    const entry = domain.ips.find((i) => i.ip === confirm.ip);
    if (confirm.kind === 'switch') {
      return {
        title: 'Сменить IP вручную',
        text: (
          <>
            A-запись <b>{domain.name}</b> будет изменена с <span className="mono">{domain.current_ip || '—'}</span> на{' '}
            <span className="mono">{confirm.ip}</span>.
            {entry?.is_blocked && <span className="text-bad"> Внимание: этот IP числится в бане.</span>}
          </>
        ),
        confirmText: 'Сменить',
        danger: !!entry?.is_blocked,
      };
    }
    if (confirm.kind === 'remove') {
      return {
        title: 'Удалить IP из списка',
        text: (
          <>
            Удалить <span className="mono">{confirm.ip}</span> из списка?
            {confirm.ip === domain.current_ip && ' Это текущий IP — A-запись в Cloudflare останется без изменений.'}
          </>
        ),
        confirmText: 'Удалить',
        danger: true,
      };
    }
    return {
      title: 'Удалить домен',
      text: (
        <>
          Удалить <b>{domain.name}</b> из мониторинга? Запись в Cloudflare не будет изменена. Из Remnawave он заново не добавится — только вручную.
        </>
      ),
      confirmText: 'Удалить домен',
      danger: true,
    };
  })();

  const notesValue = notes ?? domain.notes;
  const isIpEntry = domain.kind === 'ip';
  // автосмена имеет смысл, только если домен в Cloudflare и в списке есть запасной IP
  const canAutoSwitch = !isIpEntry && !!cf?.available && domain.ips.length > 1;
  const portValue = port ?? (domain.check_port ? String(domain.check_port) : '');
  const portDirty = port !== null && port !== (domain.check_port ? String(domain.check_port) : '');

  const startInvestigation = async () => {
    setStartingInv(true);
    try {
      await investigationsApi.start(domain.id);
      toast.success('Проверка запущена');
      reloadInvestigations();
    } catch (e) {
      toast.error(e.message);
    } finally {
      setStartingInv(false);
    }
  };

  const saveIpCheckers = async (ip, list, warning) => {
    if (warning) {
      toast.error(warning);
      return;
    }
    setSavingChecks(ip);
    try {
      const updated = await domainsApi.setIpCheckers(domain.id, ip, list);
      apply(updated);
      const entry = updated.ips.find((i) => i.ip === ip);
      const state = entry?.is_blocked === true ? 'в бане' : entry?.is_blocked === false ? 'доступен' : 'не проверен';
      toast.success(
        list ? `${ip}: учитываются только выбранные проверки — ${state}` : `${ip}: проверки как в настройках — ${state}`,
      );
    } catch (e) {
      toast.error(e.message);
    } finally {
      setSavingChecks('');
    }
  };

  const checkOne = async (ip) => {
    setCheckingIp(ip);
    try {
      apply(await domainsApi.checkOneIp(domain.id, ip));
      toast.success(`${ip} проверен`);
    } catch (e) {
      toast.error(e.message);
    } finally {
      setCheckingIp('');
    }
  };

  const savePort = async () => {
    const value = port.trim() === '' ? null : Number(port);
    if (value !== null && (!Number.isInteger(value) || value < 1 || value > 65535)) {
      toast.error('Порт должен быть от 1 до 65535');
      return;
    }
    if (await run(() => domainsApi.update(domain.id, { check_port: value }), 'Порт сохранён')) setPort(null);
  };

  return (
    <div className="page">
      <PageHeader
        back={
          <Link to="/domains" className="icon-btn" aria-label="Назад">
            <IconArrowLeft />
          </Link>
        }
        title={<span className="mono-title">{domain.name}</span>}
        subtitle={`Проверен ${formatRelative(domain.last_checked_at)}`}
        actions={
          <>
            <button type="button" className="btn btn--primary" onClick={checkNow} disabled={checking}>
              {checking ? <Spinner size={16} /> : <IconRefresh size={18} />}
              <span>Проверить</span>
            </button>
            <button
              type="button"
              className="btn btn--ghost btn--danger-text"
              onClick={() => setConfirm({ kind: 'delete' })}
            >
              <IconTrash size={18} />
              <span>Удалить</span>
            </button>
          </>
        }
      />

      <ErrorBox error={error} onRetry={reload} />

      <div className="detail-grid">
        <section className="card panel summary">
          {(isIpEntry || domain.source === 'remnawave') && (
            <div className="domain-card__tags">
              {isIpEntry && <span className="tag">IP-адрес</span>}
              {domain.source === 'remnawave' && <span className="tag tag--muted">добавлен из Remnawave</span>}
            </div>
          )}
          <div className="summary__status">
            {domain.enabled ? <DomainStatusBadge status={domain.status} /> : <Badge>Мониторинг выключен</Badge>}
            {domain.enabled && !domain.ip_check_enabled && <Badge tone="warn">Проверка IP выключена</Badge>}
            {domain.status_message && <span className="muted">{domain.status_message}</span>}
          </div>
          <div className="summary__ip">
            <span className="muted small">Текущий IP (A-запись)</span>
            <span className="mono summary__ip-value">{domain.current_ip || '—'}</span>
          </div>
          <dl className="summary__meta">
            <div>
              <dt>Последняя проверка</dt>
              <dd>{formatDateTime(domain.last_checked_at)}</dd>
            </div>
            <div>
              <dt>Последняя смена IP</dt>
              <dd>{formatDateTime(domain.last_switch_at)}</dd>
            </div>
            <div>
              <dt>Ноды Remnawave</dt>
              <dd>{domain.nodes.length ? domain.nodes.join(', ') : '—'}</dd>
            </div>
          </dl>
          <div className="summary__toggles">
            <div className="switch-group">
              <SwitchRow
                icon={IconEye}
                label="Мониторинг"
                checked={domain.enabled}
                disabled={busy}
                onChange={(v) =>
                  run(() => domainsApi.update(domain.id, { enabled: v }), v ? 'Мониторинг включён' : 'Мониторинг выключен')
                }
              />
              <SwitchRow
                child
                icon={IconScan}
                label="Проверка IP"
                checked={domain.enabled && domain.ip_check_enabled}
                disabled={busy || !domain.enabled}
                onChange={(v) =>
                  run(
                    () => domainsApi.update(domain.id, { ip_check_enabled: v }),
                    v ? 'Проверка IP включена' : 'Проверка IP выключена',
                  )
                }
              />
            </div>
            {isIpEntry ? (
              <span className="field__hint">
                Это IP-адрес, а не домен: при бане придёт уведомление, но сменить его автоматически нельзя.
              </span>
            ) : !canAutoSwitch ? (
              cf !== null && (
                <span className="field__hint">
                  Автосмена IP недоступна —{' '}
                  {!cf?.available ? 'домена нет в Cloudflare' : 'в списке один IP, менять не на что'}.
                </span>
              )
            ) : (
              <Toggle
                checked={domain.auto_switch}
                disabled={busy}
                onChange={(v) => run(() => domainsApi.update(domain.id, { auto_switch: v }), v ? 'Автосмена включена' : 'Автосмена выключена')}
                label="Автосмена IP"
                hint="Менять A-запись при бане"
              />
            )}
            <div className="field">
              <span className="field__label">Порт для проверки IP</span>
              <div className="port-field">
                <input
                  className="input"
                  type="number"
                  min={1}
                  max={65535}
                  placeholder="общий"
                  value={portValue}
                  onChange={(e) => setPort(e.target.value)}
                />
                {portDirty && (
                  <button type="button" className="btn btn--sm btn--primary" disabled={busy} onClick={savePort}>
                    Сохранить
                  </button>
                )}
              </div>
              <span className="field__hint">Пусто — порт из общих настроек (Настройки → Источники)</span>
            </div>
          </div>
        </section>

        <section className="card panel">
          <div className="panel__head">
            <h2 className="panel__title">{isIpEntry ? 'Проверка IP' : `IP-адреса · ${domain.ips.length}`}</h2>
            {!isIpEntry && (
              <button type="button" className="btn btn--sm btn--ghost" onClick={() => setBulk(true)}>
                <IconEdit size={16} />
                <span>Списком</span>
              </button>
            )}
          </div>

          {!isIpEntry && cf && !cf.available && (
            <div className="alert alert--warn cf-missing">
              <span>
                Кнопки «Назначить» нет — {cf.reason}. Сменить IP можно в панели DNS вашего хостинга: Cheker увидит
                новый IP при следующей сверке с DNS.
              </span>
              <button
                type="button"
                className="btn btn--sm btn--ghost"
                onClick={() =>
                  domainsApi
                    .cloudflare(id, true)
                    .then(setCf)
                    .catch((e) => setCf({ available: false, reason: e.message }))
                }
              >
                Проверить снова
              </button>
            </div>
          )}

          {!isIpEntry && domain.ips.length > 1 && (
            <p className="field__hint">
              Все IP регулярно проверяет T-800, а всеми источниками — при падении скорости ноды, когда T-800 заметил перемену, и кнопкой ↻. У Red Atlas лимит —
              6 проверок за 10 минут, остальные ждут в очереди.
            </p>
          )}
          {domain.ips.length === 0 ? (
            <EmptyState title="Список пуст" text="Добавьте IP, на которые можно переключать домен" />
          ) : (
            <ol className="ip-list">
              {domain.ips.map((ip, index) => {
                const state = ipState(ip);
                const isCurrent = ip.ip === domain.current_ip;
                return (
                  <li key={ip.id} className={`ip-row ${isCurrent ? 'is-current' : ''}`}>
                    <span className="ip-row__pos">{index + 1}</span>
                    <div className="ip-row__main">
                      <div className="ip-row__top">
                        <span className="mono ip-row__ip">{ip.ip}</span>
                        {isCurrent && <span className="tag">текущий</span>}
                        <Badge tone={state.tone}>{state.label}</Badge>
                      </div>
                      <span className="muted small">
                        {ip.last_checked_at ? `проверен ${formatRelative(ip.last_checked_at)}` : 'ещё не проверялся'}
                        {ip.blocked_since && ` · в бане с ${formatDateTime(ip.blocked_since)}`}
                      </span>
                      <IpDetails
                        ip={ip}
                        checkers={checkerMeta.list}
                        defaults={checkerMeta.defaults}
                        saving={savingChecks === ip}
                        onChange={(list, warning) => saveIpCheckers(ip.ip, list, warning)}
                      />
                    </div>
                    {!isIpEntry && <div className="ip-row__actions">
                      {!isCurrent && cf?.available && (
                        <button
                          type="button"
                          className="btn btn--sm btn--ghost"
                          disabled={busy}
                          onClick={() => setConfirm({ kind: 'switch', ip: ip.ip })}
                          title="Назначить этот IP в A-запись"
                        >
                          <IconSwap size={16} />
                          <span>Назначить</span>
                        </button>
                      )}
                      <button
                        type="button"
                        className="icon-btn"
                        disabled={busy || !!checkingIp}
                        onClick={() => checkOne(ip.ip)}
                        aria-label="Проверить этот IP"
                        title="Проверить этот IP сейчас (1 запрос к источникам)"
                      >
                        {checkingIp === ip.ip ? <Spinner size={16} /> : <IconRefresh size={18} />}
                      </button>
                      <button
                        type="button"
                        className="icon-btn"
                        disabled={busy || index === 0}
                        onClick={() => move(index, -1)}
                        aria-label="Выше"
                      >
                        <IconUp size={18} />
                      </button>
                      <button
                        type="button"
                        className="icon-btn"
                        disabled={busy || index === domain.ips.length - 1}
                        onClick={() => move(index, 1)}
                        aria-label="Ниже"
                      >
                        <IconDown size={18} />
                      </button>
                      <button
                        type="button"
                        className="icon-btn icon-btn--danger"
                        disabled={busy}
                        onClick={() => setConfirm({ kind: 'remove', ip: ip.ip })}
                        aria-label="Удалить"
                      >
                        <IconTrash size={18} />
                      </button>
                    </div>}
                  </li>
                );
              })}
            </ol>
          )}

          {!isIpEntry && (
          <form className="add-ip" onSubmit={addIp}>
            <input
              className="input mono"
              placeholder="Новый IP, например 1.2.3.4"
              value={newIp}
              onChange={(e) => setNewIp(e.target.value)}
              inputMode="decimal"
            />
            <button type="submit" className="btn btn--primary" disabled={busy || !newIp.trim()}>
              <IconPlus size={18} />
              <span>Добавить</span>
            </button>
          </form>
          )}
        </section>

        {domain.nodes.length > 0 && (
        <section className="card panel">
          <div className="panel__head">
            <h2 className="panel__title">Проверка после падения скорости</h2>
            <button
              type="button"
              className="btn btn--sm btn--ghost"
              disabled={startingInv || investigations?.some((i) => i.status === 'active')}
              onClick={startInvestigation}
              title="Проверить IP несколько раз с интервалом, как при падении скорости ноды"
            >
              {startingInv ? <Spinner size={14} /> : <IconRefresh size={16} />}
              <span>Запустить</span>
            </button>
          </div>
          {!investigations?.length ? (
            <EmptyState title="Проверок не было" text="Запустится сама, когда у ноды упадёт скорость" />
          ) : (
            <InvestigationList
              items={investigations}
              showDomain={false}
              onChanged={() => {
                reloadInvestigations();
                reload();
              }}
            />
          )}
        </section>
        )}

        <section className="card panel">
          <h2 className="panel__title">Заметки</h2>
          <textarea
            className="input"
            rows={3}
            placeholder="Например: хостер, срок оплаты, для каких нод"
            value={notesValue}
            onChange={(e) => setNotes(e.target.value)}
          />
          {notes !== null && notes !== domain.notes && (
            <div className="row-end">
              <button
                type="button"
                className="btn btn--sm btn--primary"
                disabled={busy}
                onClick={async () => {
                  if (await run(() => domainsApi.update(domain.id, { notes }), 'Заметки сохранены')) setNotes(null);
                }}
              >
                Сохранить
              </button>
            </div>
          )}
        </section>

        <section className="card panel">
          <h2 className="panel__title">История</h2>
          {!events?.items?.length ? (
            <EmptyState title="Событий пока нет" />
          ) : (
            <ul className="event-list">
              {events.items.map((e) => (
                <EventItem key={e.id} event={e} />
              ))}
            </ul>
          )}
        </section>
      </div>

      {bulk && (
        <BulkEditModal
          ips={domain.ips}
          onClose={() => setBulk(false)}
          onSave={(ips) => saveIps(ips, 'Список IP сохранён')}
        />
      )}

      {confirmProps && (
        <ConfirmModal {...confirmProps} busy={busy} onConfirm={doConfirm} onClose={() => setConfirm(null)} />
      )}
    </div>
  );
}
