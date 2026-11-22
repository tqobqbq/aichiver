import { ExternalLink } from 'lucide-react';
import { packageRenderHref, type CaptureId } from '@/shared/api/wire';

export const CaptureLink = ({ kind, id, url }: { kind: string; id: CaptureId; url: string }) => (
  <a href={packageRenderHref(kind, id, url)} target="_blank" rel="noopener noreferrer" title="调用站点 render 查看 Capture">
    {kind.toUpperCase()} #{id} <ExternalLink size={12} aria-hidden="true" />
  </a>
);
