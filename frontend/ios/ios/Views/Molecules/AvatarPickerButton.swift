//
//  AvatarPickerButton.swift
//  ios
//
//  Molecule: the Account screen's profile picture, made tappable.
//
//  `PhotosPicker` runs OUT OF PROCESS — the system picker hands back the ONE image the user
//  chose and the app never gains access to the library. That is why no
//  NSPhotoLibraryUsageDescription is required and no permission prompt appears, and it is the
//  same mechanism FeedbackView already relies on. The App Privacy filing already declares
//  Photos (Linked, App Functionality) because of that screen; storing the picked image on our
//  server does not change the data type, only the prose describing where it goes.
//

import PhotosUI
import SwiftUI

struct AvatarPickerButton: View {
    let avatarUrl: String?
    var size: CGFloat = 80
    var isUploading: Bool = false
    var hasAvatar: Bool = false

    /// Receives an already-processed square JPEG, never the raw photo.
    var onPicked: (Data) -> Void
    var onRemove: () -> Void
    /// The picked item could not be decoded. The caller MUST tell the user something.
    var onFailed: () -> Void

    @State private var pickedItem: PhotosPickerItem?
    @State private var showPicker = false

    /// Also while a chosen photo still comes from iCloud: a removal in between would lose the new
    /// picture, or be undone by it.
    private var isBusy: Bool { isUploading || pickedItem != nil }

    var body: some View {
        control
            .buttonStyle(.plain)
            .disabled(isBusy)
            // Attached once, outside both controls: whichever one asked, it is the same picker.
            .photosPicker(
                isPresented: $showPicker, selection: $pickedItem,
                matching: .images, photoLibrary: .shared()
            )
            .onChange(of: pickedItem) { _, item in
                guard let item else { return }
                Task {
                    // Cleared once this pick is done, so picking the SAME photo again fires
                    // onChange again — without it, a failed upload could not be retried with the
                    // same image.
                    defer { pickedItem = nil }
                    guard let raw = try? await item.loadTransferable(type: Data.self),
                          let jpeg = AvatarImageProcessor.jpegForUpload(raw) else {
                        // Both failures are real and both are silent if unhandled: an iCloud photo
                        // that never downloaded returns nil data, and a format UIImage cannot
                        // decode returns nil from the processor.
                        onFailed()
                        return
                    }
                    onPicked(jpeg)
                }
            }
    }

    /// With a picture, a tap offers both things that can be done to it. Removing used to be a long
    /// press on the picker's own button: the button won the touch, so letting go opened the picker
    /// and the question never came. Nothing on screen named it either (2026-12-27).
    @ViewBuilder
    private var control: some View {
        if hasAvatar {
            Menu {
                Button { showPicker = true } label: {
                    Label("Choose New Photo", systemImage: "photo")
                }
                // No second question: the row is a deliberate choice, and a picture can be
                // chosen again.
                Button(role: .destructive, action: onRemove) {
                    Label("Remove Photo", systemImage: "trash")
                }
            } label: {
                picture
            }
            .accessibilityLabel("Profile picture. Change or remove")
        } else {
            // Nothing to remove yet: a Remove row over the placeholder glyph would do nothing.
            Button { showPicker = true } label: { picture }
                .accessibilityLabel("Add a profile picture")
        }
    }

    private var picture: some View {
        ProfileAvatarView(avatarUrl: avatarUrl, size: size, shape: .circle)
            .overlay(alignment: .bottomTrailing) { cameraBadge }
            .overlay { uploadingOverlay }
    }

    private var cameraBadge: some View {
        Image(systemName: "camera.fill")
            .font(AppTypography.iconXS)
            // `textOnAccent` on a *Fill token — the pair that keeps white legible on a
            // saturated background in BOTH appearances.
            .foregroundColor(AppColors.textOnAccent)
            .frame(width: size * 0.32, height: size * 0.32)
            .background(Circle().fill(AppColors.primaryFill))
            // Separates the badge from the avatar behind it whatever the photo contains.
            .overlay(Circle().stroke(AppColors.background, lineWidth: 2))
    }

    @ViewBuilder
    private var uploadingOverlay: some View {
        if isBusy {
            ZStack {
                Circle().fill(AppColors.background.opacity(0.6))
                ProgressView().tint(AppColors.textPrimary)
            }
        }
    }
}

#Preview {
    VStack(spacing: AppSpacing.xl) {
        AvatarPickerButton(avatarUrl: nil, hasAvatar: false,
                           onPicked: { _ in }, onRemove: {}, onFailed: {})
        // The menu: with a picture, a tap offers to change or remove it.
        AvatarPickerButton(avatarUrl: nil, hasAvatar: true,
                           onPicked: { _ in }, onRemove: {}, onFailed: {})
        AvatarPickerButton(avatarUrl: nil, isUploading: true, hasAvatar: true,
                           onPicked: { _ in }, onRemove: {}, onFailed: {})
    }
    .frame(maxWidth: .infinity, maxHeight: .infinity)
    .background(AppColors.background)
}
