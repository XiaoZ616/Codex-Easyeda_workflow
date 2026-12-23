"""Entry point for the portable Windows stdio server."""
import multiprocessing
import sys


if __name__ == "__main__":
    multiprocessing.freeze_support()
    if sys.argv[1:] == ["--check"]:
        from eda_workflow.environment import main

        sys.exit(main())
    if len(sys.argv) > 1:
        sys.exit("Usage: easyeda-mcp.exe [--check]")

    from eda_workflow.mcp_server import main

    main()
