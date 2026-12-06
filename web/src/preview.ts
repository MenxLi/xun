import type { FileInfo, PathInfo } from './types'
import { officeFormat, type OfficeFormat } from './components/office/formats'

export type PreviewKind = 'image' | 'text' | 'pdf' | 'audio' | 'video' | OfficeFormat | 'unsupported'
export type RenderKind = 'markdown' | 'html'

export function asFileInfo(info: PathInfo): FileInfo | null {
  return info.kind === 'file' ? (info as FileInfo) : null
}

export function previewKind(entry: FileInfo): PreviewKind {
  if (entry.media_type.startsWith('image/')) return 'image'
  if (entry.is_text) return 'text'
  if (entry.media_type === 'application/pdf') return 'pdf'
  if (entry.media_type.startsWith('audio/')) return 'audio'
  if (entry.media_type.startsWith('video/')) return 'video'
  return officeFormat(entry.media_type, entry.path) ?? 'unsupported'
}

export function renderKind(mediaType: string | null, path: string): RenderKind | null {
  const extension = path.split('.').pop()?.toLowerCase() ?? ''
  if (mediaType === 'text/markdown' || mediaType === 'text/x-markdown' || extension === 'md' || extension === 'markdown') return 'markdown'
  if (mediaType === 'text/html' || extension === 'html' || extension === 'htm') return 'html'
  return null
}

// kinds without a pane-level zoom bar
export function usesNativeViewer(kind: PreviewKind): kind is 'pdf' | 'audio' | 'video' {
  return kind === 'pdf' || kind === 'audio' || kind === 'video'
}

// extensions the /thumb endpoint can rasterize server-side; extend alongside the backend
const THUMB_EXTS = new Set(['jpg', 'jpeg', 'png', 'gif', 'webp', 'bmp', 'ico', 'avif'])

export function canThumb(path: string): boolean {
  return THUMB_EXTS.has(path.split('.').pop()?.toLowerCase() ?? '')
}
