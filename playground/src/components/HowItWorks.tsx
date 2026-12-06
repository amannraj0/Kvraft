const STEPS = [
  {
    title: "Electing a leader",
    text: "Each follower runs a randomized timer. If it hears no heartbeat before the timer runs out, it asks the others for votes. A node that wins votes from a majority becomes leader for a new term.",
  },
  {
    title: "Replicating the log",
    text: "Every write goes to the leader, which appends it to its log and sends it to the followers. Followers check that their logs match before accepting, so all logs stay consistent.",
  },
  {
    title: "Committing on a majority",
    text: "Once a majority has stored an entry, it is committed and applied. Any future leader is guaranteed to have it, so a committed write can never be lost, even if nodes crash.",
  },
  {
    title: "Surviving failures",
    text: "When the network splits, only the side with a majority can elect a leader and commit. When it heals, the leader overwrites any uncommitted entries on the other side until every log matches.",
  },
];

export function HowItWorks() {
  return (
    <section id="how-it-works" className="how" aria-labelledby="how-title">
      <div className="how-inner">
        <div className="how-head">
          <h2 id="how-title">How Raft keeps the data safe</h2>
          <p>
            Everything above is the real KVRaft implementation, the same code that runs on the servers, here driving
            a simulated network that you control.
          </p>
        </div>
        <ol className="how-steps">
          {STEPS.map((s, i) => (
            <li key={s.title}>
              <span className="step-num" aria-hidden="true">{i + 1}</span>
              <h3>{s.title}</h3>
              <p>{s.text}</p>
            </li>
          ))}
        </ol>
      </div>
    </section>
  );
}
