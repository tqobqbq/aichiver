import { FileCode2 } from 'lucide-react';
import type { SiteAiFileItem, SiteAiFilePayload } from '../types';
import { CursorLoadMore, formatBytes } from '@/shared/components/Console';

interface FileBrowserProps {
  items: SiteAiFileItem[];
  selected: string | null;
  onSelect: (path: string) => void;
  content?: SiteAiFilePayload;
  loading: boolean;
  hasMoreItems: boolean;
  loadingMoreItems: boolean;
  itemsError: Error | null;
  onMoreItems: () => void;
  hasMoreContent: boolean;
  loadingMoreContent: boolean;
  contentError: Error | null;
  onMoreContent: () => void;
  onRetryContent: () => void;
}

export const FileBrowser = ({
  items,
  selected,
  onSelect,
  content,
  loading,
  hasMoreItems,
  loadingMoreItems,
  itemsError,
  onMoreItems,
  hasMoreContent,
  loadingMoreContent,
  contentError,
  onMoreContent,
  onRetryContent,
}: FileBrowserProps) => (
  <div className="package-file-browser">
    <div className="file-tree compact-file-tree">
      {items.map((item) => (
        <button
          type="button"
          className={selected === item.path ? 'selected' : ''}
          key={item.path}
          onClick={() => onSelect(item.path)}
        >
          <FileCode2 size={15} />
          <span>{item.path}</span>
          <small>
            {formatBytes(item.size)}{item.executable ? ' · executable' : ''}
          </small>
        </button>
      ))}
      <CursorLoadMore
        hasMore={hasMoreItems}
        loading={loadingMoreItems}
        error={itemsError}
        onLoad={onMoreItems}
        onRetry={onMoreItems}
        label="Load more files"
      />
    </div>
    {loading ? (
      <div className="state compact-state">Loading file</div>
    ) : contentError ? (
      <div className="state error" role="alert">
        <span>{contentError.message}</span>
        <button className="secondary small" type="button" onClick={onRetryContent}>Retry</button>
      </div>
    ) : selected ? (
      <div className="package-file-content">
        <div>
          <strong>{content?.path ?? selected}</strong>
          <small>
            {content?.type === 'text'
              ? `UTF-8 text · ${formatBytes(content.content_bytes)} / ${formatBytes(content.size)}`
              : `Binary file · ${formatBytes(content?.size)}`}
            {content?.executable ? ' · executable' : ''}
          </small>
        </div>
        {content?.type === 'bytes' ? (
          <div className="state compact-state">Binary file contents are not displayed.</div>
        ) : content?.type === 'text' ? (
          <>
            <pre className="code-block">{content.content}</pre>
            <CursorLoadMore
              hasMore={hasMoreContent}
              loading={loadingMoreContent}
              error={null}
              onLoad={onMoreContent}
              label="Load next file range"
            />
          </>
        ) : null}
      </div>
    ) : (
      <div className="state compact-state">Select a file</div>
    )}
  </div>
);
