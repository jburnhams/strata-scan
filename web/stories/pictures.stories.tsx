import type { Meta, StoryObj } from '@storybook/react-vite'
import { picturesAllGood, picturesError, picturesLoading, picturesNotAsked, pictureMarked } from '../src/mocks/handlers'
import { AppAt } from './app-at'

const meta = {
  title: 'Screens/Pictures',
  render: () => <AppAt route="/books/1/pictures" />,
  tags: ['visual-wide'],
} satisfies Meta
export default meta
type Story = StoryObj<typeof meta>

/** The 1874 book: the one drawing to look at, the engraving and its SVG side by side. */
export const ToLookAt: Story = {}
/** Every picture: a halftone kept as a picture, so the drawing side says why there is none. */
export const KeptAsPicture: Story = { render: () => <AppAt route="/books/1/pictures?show=all&picture=9" /> }
/** The line art, an engraving laid over its drawing with a swipe. */
export const Swipe: Story = { render: () => <AppAt route="/books/1/pictures?show=line&mode=swipe" /> }
/** Nothing asked yet: every picture waits for its kind. */
/** Two marks already made on the picture, one with its note. */
export const Marked: Story = { beforeEach: ({ msw }) => msw.use(pictureMarked) }
export const NotAsked: Story = { beforeEach: ({ msw }) => msw.use(picturesNotAsked) }
/** Every drawing matches its picture. */
export const AllMatch: Story = { beforeEach: ({ msw }) => msw.use(picturesAllGood) }
export const Loading: Story = { beforeEach: ({ msw }) => msw.use(picturesLoading) }
export const ServerError: Story = { beforeEach: ({ msw }) => msw.use(picturesError) }
export const Phone: Story = { tags: ['visual-phone'] }
