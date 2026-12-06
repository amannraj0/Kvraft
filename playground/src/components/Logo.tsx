/** KVRaft mark: a leader node replicating to two followers. */
export function Logo({ size = 28 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 32 32" aria-hidden="true" className="logo-mark">
      <rect width="32" height="32" rx="8" className="logo-bg" />
      <g className="logo-links">
        <path d="M16 9.5 8.5 22M16 9.5 23.5 22M8.5 22h15" />
      </g>
      <circle cx="16" cy="9.5" r="4.2" className="logo-leader" />
      <circle cx="8.5" cy="22" r="3.2" className="logo-follower" />
      <circle cx="23.5" cy="22" r="3.2" className="logo-follower" />
    </svg>
  );
}
