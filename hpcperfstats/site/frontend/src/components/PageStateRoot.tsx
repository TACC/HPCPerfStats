import type { HTMLAttributes } from "react";
import type { PageState } from "@/utils/page-state";

export type PageStateRootProps = HTMLAttributes<HTMLDivElement> & {
  state: PageState;
};

/**
 * Root element of a routed view. `<main>` belongs to the layout, so the view
 * root is the one element per page that carries `data-page-state`.
 */
export default function PageStateRoot({ state, children, ...rest }: PageStateRootProps) {
  return (
    <div data-page-state={state} {...rest}>
      {children}
    </div>
  );
}
