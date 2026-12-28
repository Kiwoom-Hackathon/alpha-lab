import { useEffect, useRef } from "react";
import { init, use } from "echarts/core";
import { LineChart, HeatmapChart } from "echarts/charts";
import {
  GridComponent,
  TooltipComponent,
  LegendComponent,
  VisualMapComponent,
} from "echarts/components";
import { CanvasRenderer } from "echarts/renderers";
use([
  LineChart,
  HeatmapChart,
  GridComponent,
  TooltipComponent,
  LegendComponent,
  VisualMapComponent,
  CanvasRenderer,
]);
export type Row = {
  date: string;
  net: number;
  benchmark: number;
  drawdown: number;
};
export type Pair = Record<
  string,
  Record<string, { days: number; corr: number | null }>
>;
export default function Chart({
  rows = [],
  draw = false,
  compare,
  pairs,
}: {
  rows?: Row[];
  draw?: boolean;
  compare?: Row[];
  pairs?: Pair;
}) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const chart = init(ref.current!),
      names = Object.keys(pairs || {}),
      label = { color: "#9cacc5" };
    const other = new Map(compare?.map((x) => [x.date, x.net]));
    const data = rows.map((x) =>
      Number((100 * (draw ? x.drawdown : x.net)).toFixed(3)),
    );
    const axis = {
      axisLabel: label,
      axisLine: { show: false },
      axisTick: { show: false },
      splitLine: { lineStyle: { color: "#243045" } },
    };
    chart.setOption(
      pairs
        ? {
            grid: { left: 85, top: 15, right: 20, bottom: 40 },
            tooltip: { renderMode: "richText" },
            visualMap: {
              min: -1,
              max: 1,
              show: false,
              inRange: { color: ["#238363", "#27385a", "#dc526e"] },
            },
            xAxis: {
              ...axis,
              type: "category",
              data: names.map((x) => x.slice(0, 7)),
            },
            yAxis: {
              ...axis,
              type: "category",
              data: names.map((x) => x.slice(0, 7)),
            },
            series: [
              {
                type: "heatmap",
                label: { show: names.length < 12, color: "white" },
                data: names.flatMap((a, i) =>
                  names.map((b, j) => [
                    i,
                    j,
                    pairs[a][b].corr?.toFixed(2) ?? "-",
                  ]),
                ),
              },
            ],
          }
        : {
            animation: false,
            tooltip: {
              trigger: "axis",
              renderMode: "richText",
              valueFormatter: (x: number) => (x == null ? "—" : x + "%"),
            },
            legend: { right: 8, top: 0, textStyle: label },
            grid: { left: 60, top: 42, right: 20, bottom: 35 },
            xAxis: {
              ...axis,
              type: "category",
              boundaryGap: false,
              data: rows.map((x) => x.date),
              axisLabel: { ...label, hideOverlap: true },
            },
            yAxis: {
              ...axis,
              type: "value",
              scale: true,
              axisLabel: { ...label, formatter: "{value}%" },
            },
            series: [
              {
                name: draw ? "낙폭" : "전략",
                type: "line",
                showSymbol: false,
                data,
                color: draw ? "#ff798b" : "#639dff",
                areaStyle: { opacity: 0.09 },
              },
              ...(draw
                ? []
                : [
                    {
                      name: compare ? "비교 전략" : "동일비중",
                      type: "line",
                      showSymbol: false,
                      color: "#68cfc0",
                      data: rows.map((x) => {
                        const v = compare ? other.get(x.date) : x.benchmark;
                        return v == null ? null : Number((100 * v).toFixed(3));
                      }),
                    },
                  ]),
            ],
          },
    );
    const observer = new ResizeObserver(() => chart.resize());
    observer.observe(ref.current!);
    return () => {
      observer.disconnect();
      chart.dispose();
    };
  }, [rows, draw, compare, pairs]);
  return <div ref={ref} style={{ height: 270 }} />;
}
