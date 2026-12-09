import MachineRouteClient from "./machine-route-client";

export function generateStaticParams() {
  return [
    { slug: [] as string[] },
    { slug: ["jobs"] },
    { slug: ["admin_monitor"] },
    { slug: ["job_monitor"] },
    { slug: ["power_efficiency"] },
    { slug: ["api-key"] },
  ];
}

export default function MachineCatchAllPage() {
  return <MachineRouteClient />;
}
