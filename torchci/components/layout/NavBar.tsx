import { benchmarkNavGroup } from "components/benchmark_v3/pages/BenchmarkListPage";
import styles from "components/layout/NavBar.module.css";
import Link from "next/link";
import { ReactNode } from "react";
import { AiFillGithub } from "react-icons/ai";
import ThemeModePicker from "../common/ThemeModePicker";
import LoginSection from "./LoginSection";
import { NavBarGroupDropdown, NavItem } from "./NavBarGroupDropdown";

// The title of a dropdown that is also a link. A click follows it; on a touch
// device the tap is what opens the dropdown, so there it leads nowhere.
function DropdownTitleLink({
  href,
  children,
}: {
  href: string;
  children: ReactNode;
}) {
  return (
    <Link
      href={href}
      prefetch={false}
      onClick={(e) => {
        const isTouchDevice =
          typeof window !== "undefined" &&
          ("ontouchstart" in window || navigator.maxTouchPoints > 0);
        if (isTouchDevice) {
          e.preventDefault();
        }
      }}
    >
      {children}
    </Link>
  );
}

function NavBar() {
  const benchmarkDropdown = benchmarkNavGroup;

  // The test hub's page of each repository, named as owner/name. The
  // dropdown's title opens the first, which is where /tests redirects.
  const testsDropdown: NavItem[] = [
    "pytorch/pytorch",
    "pytorch/executorch",
  ].map((repo) => ({
    label: repo,
    route: `/tests/${repo}`,
    type: "item",
  }));

  const devInfraDropdown: NavItem[] = [
    {
      name: "TTS",
      href: "/tts",
    },
    {
      name: "Queue Time Analysis",
      href: "/queue_time_analysis",
    },
    {
      name: "Reliability Metrics",
      href: "/reliability",
    },
    {
      name: "OSDC Migration",
      href: "/osdc_migration",
    },
    {
      name: "Flaky Trunk",
      href: "/flaky_trunk",
    },
    {
      name: "Target Determinator",
      href: "/target_determinator",
    },
    {
      name: "Failures Classifier",
      href: "/failedjobs/pytorch/pytorch/main",
    },

    {
      name: "Disabled Tests",
      href: "/disabled",
    },
    {
      name: "Cost Analysis",
      href: "/cost_analysis",
    },
    {
      name: "Query Execution Metrics",
      href: "/query_execution_metrics",
    },
    {
      name: "Build Time Metrics",
      href: "/build_time_metrics",
    },
    {
      name: "Utilization Workflow Report",
      href: "/utilization/report?group_by=workflow_name",
    },
    {
      name: "PyTorch Runners",
      href: "/runners/pytorch",
    },
    {
      name: "Test File Reports",
      href: "/tests/fileReport",
    },
    {
      name: "CUDA Trunk test stats",
      href: "/cuda_test_stats",
    },
    {
      name: "MacOS test stats",
      href: "/mac_test_stats",
    },
    {
      name: "ROCm test stats",
      href: "/rocm_test_stats",
    },
  ].map((item) => ({
    label: item.name,
    route: item.href,
    type: "item",
  }));

  const metricsDropdown = [
    {
      name: "Metrics",
      href: "/metrics",
    },
    {
      name: "vLLM CI metrics",
      href: "/metrics/vllm",
    },
    {
      name: "Autorevert Metrics",
      href: "/metrics/autorevert",
    },
    {
      name: "Claude Billing",
      href: "/claude_billing",
    },
    {
      name: "CRCR Metrics",
      href: "/crcr/metrics",
    },
    {
      name: "GreenLight Quality",
      href: "/greenlight_quality",
    },
    {
      name: "AI Suppression Quality",
      href: "/metrics/ai_suppression",
    },
    {
      name: "Module Triage",
      href: "/triage/modules",
    },
  ].map((item) => ({
    label: item.name,
    route: item.href,
    type: "item" as const,
  }));

  return (
    <div className={styles.navbar}>
      <div>
        <ul className={styles.navbarlinkslist}>
          <li className={styles.homeLink}>
            <Link prefetch={false} href="/">
              PyTorch CI HUD
            </Link>
          </li>
          <li>
            <Link prefetch={false} href="/hud/pytorch/pytorch/main">
              PyTorch
            </Link>
          </li>
          <li>
            <Link prefetch={false} href="/hud/pytorch/executorch/main">
              ExecuTorch
            </Link>
          </li>
          <li>
            <Link prefetch={false} href="/hud/pytorch/vision/main">
              TorchVision
            </Link>
          </li>
          <li>
            <Link prefetch={false} href="/hud/pytorch/helion/main">
              Helion
            </Link>
          </li>
        </ul>
      </div>
      <div
        style={{
          marginLeft: "auto",
          marginRight: "0px",
          display: "flex",
          alignItems: "center",
        }}
      >
        <ul className={styles.navbarlinkslist}>
          <NavBarGroupDropdown
            title={
              <DropdownTitleLink href={testsDropdown[0].route}>
                Tests ▾
              </DropdownTitleLink>
            }
            // showCarrot false since the spacing is unusual if we use the
            // default
            showCarrot={false}
            items={testsDropdown}
          />
          <li>
            <Link prefetch={false} href="/crcr">
              CRCR
            </Link>
          </li>
          <li>
            <Link href="https://github.com/pytorch/test-infra/issues/new?assignees=&labels=&template=feature_request.yaml&title=%5Bfeature%5D%3A+">
              Requests
            </Link>
          </li>
          <li>
            <Link prefetch={false} href="/kpis">
              KPIs
            </Link>
          </li>
          <NavBarGroupDropdown title="Benchmarks" items={benchmarkDropdown} />
          <NavBarGroupDropdown
            title={
              <DropdownTitleLink href="/metrics">Metrics ▾</DropdownTitleLink>
            }
            // showCarrot false since the spacing is unusual if we use the
            // default
            showCarrot={false}
            items={metricsDropdown}
          />
          <NavBarGroupDropdown title="Dev Infra" items={devInfraDropdown} />
          <li>
            <Link href="https://github.com/pytorch/pytorch/wiki/Using-hud.pytorch.org">
              Help
            </Link>
          </li>
          <li
            style={{ cursor: "pointer", display: "flex", alignItems: "center" }}
          >
            <Link
              href="https://github.com/pytorch/test-infra/tree/main/torchci"
              passHref
              style={{
                color: "var(--icon-color)",
                display: "flex",
                alignItems: "center",
              }}
            >
              <AiFillGithub />
            </Link>
          </li>
          <li>
            <ThemeModePicker />
          </li>
          <LoginSection></LoginSection>
        </ul>
      </div>
    </div>
  );
}

export default NavBar;
