import { useRenderPreview } from '../lib/renderPreview';

export const CaptureActions = ({ renderHref }: { renderHref: string }) => {
  const { openPreview } = useRenderPreview();
  return (
    <span className="row-actions">
      <a href={renderHref} target="_blank" rel="noreferrer">
        render
      </a>
      <button type="button" className="small secondary" onClick={() => openPreview(renderHref)}>
        preview
      </button>
    </span>
  );
};
