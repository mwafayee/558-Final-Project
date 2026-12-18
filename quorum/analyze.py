"""Build CSV summaries and Matplotlib figures from the raw trials."""
import argparse
import csv
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

from .experiment import CONFIGS

PHASES = (("normal", "whole", "Normal"), ("down", "whole", "Down"),
          ("slow", "whole", "Slow"), ("recovery", "before", "Before recovery"),
          ("recovery", "after", "After recovery"))
COLORS = ["#007f85", "#434c9d", "#b55814", "#8f395e"]


def read(path):
    with path.open(newline="") as file:
        return list(csv.DictReader(file))


def write(path, rows):
    with path.open("w", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def percentile(samples, fraction):
    samples = sorted(samples)
    if not samples:
        return None
    position = (len(samples) - 1) * fraction
    lower = int(position)
    weight = position - lower
    return round(samples[lower] * (1 - weight) + samples[min(lower + 1, len(samples) - 1)] * weight, 3)


def summarize(rows, by_repeat=False):
    repeats = sorted({int(row["repeat"]) for row in rows}) if by_repeat else [None]
    summary = []
    for config in CONFIGS:
        for scenario, phase, label in PHASES:
            for operation in ("read", "write"):
                for repetition in repeats:
                    group = [
                        row for row in rows if
                        (row["config"], row["scenario"], row["phase"], row["operation"]) ==
                        (config, scenario, phase, operation)
                        and (repetition is None or int(row["repeat"]) == repetition)
                    ]
                    if not group:
                        raise ValueError(f"Missing performance rows for {config}, {label}, {operation}")
                    successful = [row for row in group if row["status"] == "200"]
                    stale = sum(int(row["stale"]) for row in successful) if operation == "read" else None
                    latencies = [float(row["latency_ms"]) for row in group]
                    summary.append({
                        "config": config, "condition": label, "operation": operation,
                        "repeat": repetition, "attempts": len(group), "successes": len(successful),
                        "availability_pct": round(100 * len(successful) / len(group), 3),
                        "p50_ms": percentile(latencies, .50), "p99_ms": percentile(latencies, .99),
                        "stale_count": stale,
                        "stale_pct": round(100 * stale / len(successful), 3)
                        if stale is not None and successful else None,
                    })
    return summary


def performance_figure(folder, summary, metric, label, operations):
    fig, axes = plt.subplots(len(operations), 1, figsize=(10, 2.8 * len(operations) + 1),
                             squeeze=False, layout="constrained")
    labels = [condition for _, _, condition in PHASES]
    for ax, operation in zip(axes[:, 0], operations):
        for i, (config, (r, w)) in enumerate(CONFIGS.items()):
            data = {row["condition"]: row[metric] for row in summary
                    if row["config"] == config and row["operation"] == operation}
            x = [j + (i - 1.5) * .19 for j in range(len(labels))]
            bars = ax.bar(x, [data[key] or 0 for key in labels], width=.18, color=COLORS[i],
                          label=f"{config.title()} ({r},{w})")
            if metric == "stale_pct":
                for position, key in zip(x, labels):
                    if data[key] is None:
                        ax.annotate("×", (position, 0), ha="center", va="bottom", color=COLORS[i])
                    elif data[key] == 0:
                        ax.plot(position, 0, ".", color=COLORS[i], clip_on=False)
            if metric == "availability_pct":
                ax.set_ylim(0, 110)
                for bar in bars:
                    if bar.get_height() == 0:
                        ax.annotate("0", (bar.get_x() + bar.get_width() / 2, 0),
                                    ha="center", va="bottom", fontsize=7)
        ax.set(title=operation.title() + "s", ylabel=label, xticks=range(len(labels)), xticklabels=labels)
        ax.set_axisbelow(True)
        ax.grid(axis="y", alpha=.2)
        ax.spines[["top", "right"]].set_visible(False)
    axes[0, 0].legend(ncols=4, loc="lower left", bbox_to_anchor=(0, 1.14), frameon=False)
    fig.savefig(folder / f"{metric}.png", dpi=160)
    plt.close(fig)


def analyze(folder):
    rows = read(folder / "performance.csv")
    summary = summarize(rows)
    write(folder / "performance-summary.csv", summary)
    write(folder / "performance-by-repeat.csv", summarize(rows, by_repeat=True))
    performance_figure(folder, summary, "availability_pct", "Availability (%)", ("read", "write"))
    for name in ("p50", "p99"):
        performance_figure(folder, summary, f"{name}_ms", f"{name} latency (ms)", ("read", "write"))
    performance_figure(folder, summary, "stale_pct", "Stale reads (%)", ("read",))

    trials = read(folder / "consistency.csv")
    controlled = []
    for config in CONFIGS:
        group = [int(row["stale"]) for row in trials if row["config"] == config]
        controlled.append({"config": config, "trials": len(group), "stale_count": sum(group),
                           "stale_pct": round(100 * sum(group) / len(group), 3)})
    write(folder / "consistency-summary.csv", controlled)
    fig, ax = plt.subplots(figsize=(8, 3.8), layout="constrained")
    percentages = [row["stale_pct"] for row in controlled]
    bars = ax.bar([name.title() for name in CONFIGS], percentages, color=COLORS, width=.52)
    ax.bar_label(bars, [f"{p:g}%  ({row['stale_count']}/{row['trials']})"
                        for p, row in zip(percentages, controlled)], padding=4)
    ax.set_ylim(0, max(5, max(percentages) * 1.24))
    ax.set(title="Controlled write-lag trials", ylabel="Stale reads (%)")
    ax.set_axisbelow(True)
    ax.grid(axis="y", alpha=.2)
    ax.spines[["top", "right"]].set_visible(False)
    fig.savefig(folder / "consistency.png", dpi=160)
    plt.close(fig)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results", type=Path, default=Path("results"))
    analyze(parser.parse_args().results)
