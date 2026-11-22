import { useEffect, useState, type AnchorHTMLAttributes, type MouseEvent } from 'react';

const ROUTE_EVENT = 'aichiver:navigate';

export const navigate = (path: string, options: { replace?: boolean } = {}) => {
  if (options.replace) window.history.replaceState(null, '', path);
  else window.history.pushState(null, '', path);
  window.dispatchEvent(new Event(ROUTE_EVENT));
  if (!options.replace) {
    window.scrollTo(0, 0);
    window.requestAnimationFrame(() => document.querySelector<HTMLElement>('h1')?.focus({ preventScroll: true }));
  }
};

export const useLocation = () => {
  const [location, setLocation] = useState(() => window.location.href);
  useEffect(() => {
    const update = () => setLocation(window.location.href);
    window.addEventListener('popstate', update);
    window.addEventListener(ROUTE_EVENT, update);
    return () => {
      window.removeEventListener('popstate', update);
      window.removeEventListener(ROUTE_EVENT, update);
    };
  }, []);
  return new URL(location);
};

export const usePathname = () => useLocation().pathname;

export const SpaLink = ({ href, onClick, ...props }: AnchorHTMLAttributes<HTMLAnchorElement>) => {
  const pathname = usePathname();
  const follow = (event: MouseEvent<HTMLAnchorElement>) => {
    onClick?.(event);
    if (
      event.defaultPrevented
      || event.button !== 0
      || event.metaKey
      || event.ctrlKey
      || event.shiftKey
      || event.altKey
      || !href
      || href.startsWith('#')
    ) return;
    const target = new URL(href, window.location.href);
    if (target.origin !== window.location.origin) return;
    event.preventDefault();
    navigate(`${target.pathname}${target.search}${target.hash}`);
  };
  return <a href={href} aria-current={href === pathname ? 'page' : undefined} onClick={follow} {...props} />;
};
