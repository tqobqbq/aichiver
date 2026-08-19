import { useState } from 'react';
import { ExecutionState } from './components/ExecutionState';
import { FrontierState } from './components/FrontierState';
import { ManualCapture } from './components/ManualCapture';
import { PeriodicState } from './components/PeriodicState';
import type { TraceTarget } from './components/ManualCapture';

export const CrawlPage = () => {
  const [traceTarget, setTraceTarget] = useState<TraceTarget | null>(null);

  return (
    <div className="page-stack">
      <ManualCapture onInspect={setTraceTarget} />
      <FrontierState onInspect={setTraceTarget} />
      <div className="two-column">
        <PeriodicState />
        <ExecutionState traceTarget={traceTarget} onInspect={setTraceTarget} />
      </div>
    </div>
  );
};
