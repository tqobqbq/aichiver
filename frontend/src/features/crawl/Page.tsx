import { FrontierState } from './components/FrontierState';
import { ManualCapture } from './components/ManualCapture';
import { PeriodicState } from './components/PeriodicState';

export const CrawlPage = () => (
    <div className="page-stack">
      <ManualCapture />
      <FrontierState />
      <PeriodicState />
    </div>
  );
