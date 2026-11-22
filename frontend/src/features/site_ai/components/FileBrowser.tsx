import type { ComponentProps } from 'react';
import { FileCode2 } from 'lucide-react';
import type { SiteAiFileItem, SiteAiFilePayload } from '../types';
import { CursorLoadMore, QueryState } from '@/shared/components/Console';
import { formatBytes } from '@/shared/lib/format';

interface FileBrowserProps {
  items: SiteAiFileItem[];
  selected: string | null;
  onSelect: (path: string) => void;
  content?: SiteAiFilePayload;
  itemsQuery: ComponentProps<typeof CursorLoadMore>['query'];
  contentQuery: ComponentProps<typeof QueryState>['query'] & ComponentProps<typeof CursorLoadMore>['query'];
  contentError: Error | null;
}

export const FileBrowser = ({ items, selected, onSelect, content, itemsQuery, contentQuery, contentError }: FileBrowserProps) => (
  <div className="package-file-browser">
    <div className="file-tree compact-file-tree">
      {items.map((item) => (
        <button type="button" aria-current={selected === item.path} key={item.path} onClick={() => onSelect(item.path)}>
          <FileCode2 size={15} />
          <span>{item.path}</span>
          <small>{formatBytes(item.size)}{item.executable ? ' · executable' : ''}</small>
        </button>
      ))}
      <CursorLoadMore query={itemsQuery} label="Load more files" />
    </div>
    <div><QueryState query={contentQuery} error={contentError}>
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
            <CursorLoadMore query={contentQuery} label="Load next file range" />
          </>
        ) : null}
      </div>
    </QueryState></div>
  </div>
);
