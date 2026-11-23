// Package the signed dashboard .app as a drag-to-install UDIF image.
// From this directory: go run . <path-to-app> <output.dmg>
package main

import (
	"fmt"
	"os"
	"path/filepath"
	"time"

	"github.com/leaanthony/dmg/hfsplus"
	"github.com/leaanthony/dmg/udif"
)

func bundleEntry(path, relative string) (*hfsplus.Entry, error) {
	info, err := os.Lstat(path)
	if err != nil {
		return nil, err
	}
	entry := &hfsplus.Entry{Name: info.Name()}
	if info.IsDir() {
		entry.Kind = hfsplus.KindDir
		children, err := os.ReadDir(path)
		if err != nil {
			return nil, err
		}
		for _, child := range children {
			childPath := filepath.Join(path, child.Name())
			item, err := bundleEntry(childPath, filepath.Join(relative, child.Name()))
			if err != nil {
				return nil, err
			}
			entry.Children = append(entry.Children, item)
		}
		return entry, nil
	}
	if !info.Mode().IsRegular() {
		return nil, fmt.Errorf("unexpected bundle entry %s", path)
	}
	entry.Kind = hfsplus.KindFile
	if filepath.ToSlash(relative) == "Contents/MacOS/TranstehcomKPI" {
		// Windows does not supply Unix permissions. Finder needs this bit.
		entry.Mode = 0755
	}
	entry.Data, err = os.ReadFile(path)
	return entry, err
}

func packageDMG(bundle, output string) error {
	requiredFiles := []string{
		"Contents/MacOS/TranstehcomKPI",
		"Contents/Info.plist",
		"Contents/Resources/Transtehcom.icns",
		"Contents/_CodeSignature/CodeResources",
	}
	for _, required := range requiredFiles {
		info, err := os.Stat(filepath.Join(bundle, required))
		if err != nil {
			return err
		}
		if !info.Mode().IsRegular() || info.Size() == 0 {
			return fmt.Errorf("missing bundle file %s", required)
		}
	}
	app, err := bundleEntry(filepath.Clean(bundle), "")
	if err != nil {
		return err
	}
	icon, err := os.ReadFile(filepath.Join(bundle, "Contents/Resources/Transtehcom.icns"))
	if err != nil {
		return err
	}
	volume := hfsplus.Volume{
		Name:            "Transtehcom KPI",
		CreatedAt:       time.Now(),
		RootFinderFlags: 0x0400, // Finder's kHasCustomIcon.
		Children: []*hfsplus.Entry{
			app,
			{Name: "Applications", Kind: hfsplus.KindSymlink, Target: "/Applications"},
			{Name: ".VolumeIcon.icns", Kind: hfsplus.KindFile, Data: icon},
		},
	}
	raw, err := hfsplus.Build(&volume)
	if err != nil {
		return err
	}
	image, err := os.CreateTemp(filepath.Dir(output), ".dashboard-*.dmg")
	if err != nil {
		return err
	}
	defer os.Remove(image.Name())
	if err := udif.Build(image, raw, "whole disk (Apple_HFS : 0)"); err != nil {
		image.Close()
		return err
	}
	if err := image.Close(); err != nil {
		return err
	}
	if err := os.Chmod(image.Name(), 0644); err != nil {
		return err
	}
	return os.Rename(image.Name(), output)
}

func main() {
	if len(os.Args) != 3 {
		fmt.Fprintln(os.Stderr, "usage: go run . <path-to-app> <output.dmg>")
		os.Exit(2)
	}
	if err := packageDMG(os.Args[1], os.Args[2]); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}
