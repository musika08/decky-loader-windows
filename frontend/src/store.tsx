import { compare, validate } from 'compare-versions';

import { DisabledPlugin, InstallType, Plugin, installPlugin, installPlugins } from './plugin';
import { getSetting, setSetting } from './utils/settings';
import { WINDOWS_STORE_URL, mergePluginLists, mergeVersionLists } from './windowsStore';

// A store reply as JSON, or null when it cannot be fetched or parsed (so the other store still shows).
// The Windows store is static GitHub Pages: a custom header would trigger a CORS preflight that Pages does not
// answer, so the fetch fails inside Steam. It is fetched as a plain GET (verified live 2026-10-24).
async function fetchStoreJson(url: string, version: string, signal?: AbortSignal): Promise<unknown> {
  const init: RequestInit = url.startsWith(WINDOWS_STORE_URL)
    ? { method: 'GET', signal }
    : { method: 'GET', signal, headers: { 'X-Decky-Version': version } };
  const response = await fetch(url, init);
  if (!response.ok) throw new StoreRequestError(response.status);
  return response.json();
}

/** The selected store and the Windows list. One of them failing is tolerated; if nothing loads, the selected store's error is thrown. */
async function fetchStoreWithWindows(
  storeURL: string,
  path: string,
  version: string,
  signal?: AbortSignal,
): Promise<[unknown, unknown]> {
  const [main, windows] = await Promise.allSettled([
    fetchStoreJson(storeURL + path, version, signal),
    storeURL === WINDOWS_STORE_URL ? Promise.resolve(null) : fetchStoreJson(WINDOWS_STORE_URL + path, version, signal),
  ]);
  const value = (r: PromiseSettledResult<unknown>) => (r.status === 'fulfilled' ? r.value : null);
  if (main.status === 'rejected') {
    console.warn('Store fetch failed', storeURL + path, main.reason);
    if (!value(windows)) throw main.reason;
  }
  if (windows.status === 'rejected') console.warn('Store fetch failed', WINDOWS_STORE_URL + path, windows.reason);
  return [value(main), value(windows)];
}

export enum Store {
  Default,
  Testing,
  Custom,
}

export enum SortOptions {
  name = 'name',
  date = 'date',
  downloads = 'downloads',
}

export enum SortDirections {
  ascending = 'asc',
  descending = 'desc',
}

export interface StorePluginVersion {
  name: string;
  hash: string;
  artifact: string | undefined | null;
}

export type UpdateEndpointVersions = { [name: string]: [version: string, hash: string, artifact?: string] };

export interface StorePlugin {
  id: number;
  name: string;
  versions: StorePluginVersion[];
  author: string;
  description: string;
  tags: string[];
  image_url: string;
}

export interface PluginInstallRequest {
  plugin: string;
  selectedVer: StorePluginVersion;
  installType: InstallType;
}

// name: version
export type PluginUpdateMapping = Map<string, StorePluginVersion>;

export class StoreRequestError extends Error {
  constructor(public readonly status: number) {
    super(`Plugin store request failed (HTTP ${status})`);
    this.name = 'StoreRequestError';
  }
}

export async function getStore(): Promise<Store> {
  return await getSetting<Store>('store', Store.Default);
}

export async function getStoreBaseURL(): Promise<string> {
  let store = await getSetting<Store | null>('store', null);
  let customURL = await getSetting<string>('store-url', 'https://plugins.deckbrew.xyz/plugins');
  let storeURL;
  if (store === null) {
    console.log('Could not get store, using Default.');
    await setSetting('store', Store.Default);
    store = Store.Default;
  }
  switch (+store) {
    case Store.Default:
      storeURL = 'https://plugins.deckbrew.xyz/plugins';
      break;
    case Store.Testing:
      storeURL = 'https://testing.deckbrew.xyz/plugins';
      break;
    case Store.Custom:
      storeURL = customURL;
      break;
    default:
      console.error('Somehow you ended up without a standard URL, using the default URL.');
      storeURL = 'https://plugins.deckbrew.xyz/plugins';
      break;
  }
  return storeURL;
}

export async function getPluginList(
  sort_by: SortOptions | null = null,
  sort_direction: SortDirections | null = null,
  signal?: AbortSignal,
): Promise<StorePlugin[]> {
  let query: URLSearchParams | string = new URLSearchParams();
  sort_by && query.set('sort_by', sort_by);
  sort_direction && query.set('sort_direction', sort_direction);
  query = '?' + String(query);

  const version = await window.DeckyPluginLoader.updateVersion();
  const storeURL = await getStoreBaseURL();

  // The Windows plugin list is shown next to the selected store (once, if that store already is ours).
  const [main, windows] = await fetchStoreWithWindows(storeURL, query, version.current, signal);
  const data = mergePluginLists<StorePlugin>(main, windows);
  return data;
}

export async function getVersionList(): Promise<UpdateEndpointVersions> {
  const data = await getStoreData('/versions');
  if (!data || typeof data !== 'object' || Array.isArray(data)) {
    throw new Error('Plugin store returned an invalid version list');
  }
  return data as UpdateEndpointVersions;
}

async function getStoreData(path: string, signal?: AbortSignal): Promise<unknown> {
  const version = await window.DeckyPluginLoader.updateVersion();
  const storeURL = await getStoreBaseURL();

  const [main, windows] = await fetchStoreWithWindows(storeURL, path, version.current, signal);
  return mergeVersionLists(main, windows) as UpdateEndpointVersions;
}

export async function installFromURL(url: string) {
  const splitURL = url.split('/');
  await installPlugin(url, splitURL[splitURL.length - 1].replace('.zip', ''));
}

export async function requestPluginInstall(plugin: string, selectedVer: StorePluginVersion, installType: InstallType) {
  const artifactUrl = selectedVer.artifact ?? pluginUrl(selectedVer.hash);
  await installPlugin(artifactUrl, plugin, selectedVer.name, selectedVer.hash, installType);
}

export async function requestMultiplePluginInstalls(requests: PluginInstallRequest[]) {
  await installPlugins(
    requests.map(({ plugin, installType, selectedVer }) => ({
      name: plugin,
      artifact: selectedVer.artifact ?? pluginUrl(selectedVer.hash),
      version: selectedVer.name,
      hash: selectedVer.hash,
      install_type: installType,
    })),
  );
}

export async function checkForPluginUpdates(plugins: (Plugin | DisabledPlugin)[]): Promise<PluginUpdateMapping> {
  const serverData = await getVersionList();
  const updateMap = new Map<string, StorePluginVersion>();
  for (let plugin of plugins) {
    const remotePlugin = serverData?.[plugin.name];
    //FIXME: Ugly hack since plugin.version might be null during evaluation,
    //so this will set the older version possible
    const curVer = plugin.version ? plugin.version : '0.0.0';

    if (
      remotePlugin &&
      plugin.version != remotePlugin[0] &&
      validate(remotePlugin[0]) &&
      validate(curVer) &&
      compare(remotePlugin[0], curVer, '>')
    ) {
      updateMap.set(plugin.name, {
        name: remotePlugin[0],
        hash: remotePlugin[1],
        artifact: remotePlugin[2],
      });
    }
  }
  return updateMap;
}

function pluginUrl(hash: string) {
  return `https://cdn.tzatzikiweeb.moe/file/steam-deck-homebrew/versions/${hash}.zip`;
}
